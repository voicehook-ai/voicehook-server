"""SMS über die Telnyx Messaging API (notify_me + Bestätigungscode), Produktentscheidung 19.10.2026.

Aktiv nur, wenn VOICEHOOK_PHONE_CALLS an ist UND TELNYX_API_KEY sowie
VOICEHOOK_TELNYX_MESSAGING_PROFILE_ID gesetzt sind (install() beim Start). Absender:
notify_me.sender_id() (alphanumerisch, Default 'voicehookAI'); für den Code dieselbe Kennung.
Kein Klartext von Nummer, Code oder Text im Log.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import urllib.request

logger = logging.getLogger("voicehook.telnyx_sms")

API_URL = "https://api.telnyx.com/v2/messages"
KEY_ENV = "TELNYX_API_KEY"
PROFILE_ENV = "VOICEHOOK_TELNYX_MESSAGING_PROFILE_ID"
TIMEOUT_S = 15


def configured() -> bool:
    return bool(os.environ.get(KEY_ENV) and os.environ.get(PROFILE_ENV))


def _post(e164: str, text: str, sender: str) -> float:
    body = json.dumps({"from": sender, "to": e164, "text": text,
                       "messaging_profile_id": os.environ[PROFILE_ENV]}).encode()
    req = urllib.request.Request(API_URL, data=body, method="POST", headers={
        "Authorization": f"Bearer {os.environ[KEY_ENV]}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:  # noqa: S310  feste https-URL
        data = json.loads(r.read() or b"{}").get("data") or {}
    try:
        return float((data.get("cost") or {}).get("amount") or 0)
    except (TypeError, ValueError):
        return 0.0


class TelnyxSms:
    async def send(self, e164: str, text: str, sender_id: str) -> float:
        from . import notify_me  # noqa: PLC0415

        usd = await asyncio.to_thread(_post, e164, text, sender_id)
        return usd if usd > 0 else notify_me.sms_est_usd()


VERIFY_TEXT = {"de": "voicehook: Dein Bestätigungscode ist {code}. Gilt 10 Minuten.",
               "en": "voicehook: Your confirmation code is {code}. Valid for 10 minutes."}


def verify_text(code: str, lang: str | None) -> str:
    return VERIFY_TEXT.get(lang or "en", VERIFY_TEXT["en"]).format(code=code)


def verify_sender(channel: str, e164: str, code: str) -> None:
    """phone_verify-Sender: nur SMS (Rückruf mit Code kommt mit dem Wähler). Sprache: Konto der Nummer."""
    from . import notify_me, phone  # noqa: PLC0415

    if channel != "sms":
        raise RuntimeError("channel not supported")
    _post(e164, verify_text(code, phone.account_lang(e164=e164)), notify_me.sender_id())


def install() -> bool:
    from . import call_me, notify_me, phone_verify  # noqa: PLC0415

    if not (call_me.flag_on() and configured()):
        return False
    notify_me.set_sms_sender(TelnyxSms())
    phone_verify.set_sender(verify_sender)
    logger.info("[sms] telnyx sender installed")
    return True
