"""Aufladen + Wallet (portiert aus voicehook-v3 stripe_routes.py, Issue #53).

Ablauf (Produktentscheidung 01.10.2026, Login-Pflicht seit 05.10.2026):
  1. /aufladen: nur ANGEMELDET (Google, GitHub oder E-Mail-Link, d. h. X-Wallet-Token
     eines Kontos mit bestätigter Mail, logged_in_account) Betrag wählen ->
     POST /api/checkout -> Stripe Checkout. Ohne Login 401 "login required".
     Guthaben hängt damit immer an einem Konto.
     Der Server merkt sich die Session für dieses Konto (db.register_checkout).
  2. Stripe -> POST /api/stripe/webhook (Signatur geprüft) -> Guthaben auf genau das
     Konto, für das WIR die Session angelegt haben (checkout_sessions), idempotent je
     Session. Metadaten (vh_account) und Stripe-Mail entscheiden nie. Unbekannte
     Session, fehlendes oder nicht bestätigtes Konto: keine Gutschrift, Alarm im
     Log (ERROR "[billing] ALARM"), 200 an Stripe.
  3. Stripe leitet zurück auf /aufladen?session_id=... -> GET /api/checkout/status
     (nur das angemeldete Konto der Session) bis die Gutschrift da ist. Kein neues
     Token, kein Wiederherstellungs-Link: auf anderen Geräten meldet man sich an.
  4. Calls: NUR host-call / live-room (wer den Raum anlegt) nehmen das Token im
     Header X-Wallet-Token an und binden den neuen Raum an das Konto; der Worker
     bucht dann echten Verbrauch x Faktor ab (billing/pricing.py). /api/token
     (Beitritt per Einladung) bindet nie: ein Gast zahlt nie für fremde Räume.
  5. Erstattung/Rückbuchung (charge.refunded, charge.dispute.created) ziehen den
     Betrag wieder ab (Saldo nie unter 0, Fehlbetrag vermerkt), idempotent.

Reihenfolge im Call: erst Gratis-Euro (freetier.py), dann Guthaben
(payer_for_call). Gating per Env greift nur, wenn das Gratis-Kontingent des Modus
aus ist: VOICEHOOK_REQUIRE_CREDITS_NORMAL=0, VOICEHOOK_REQUIRE_CREDITS_LIVE=0
  (1 = ohne angemeldetes Konto mit Saldo > 0 antwortet host-call/live-room mit 402).

Login (Magic-Link, Produktentscheidung 01.10.): POST /api/login {email} schickt einen Link an
die Adresse; POST /api/login/verify {token, nonce} tauscht ihn einmalig (15 min)
gegen ein Wallet-Token für das Konto mit dieser BESTÄTIGTEN Adresse. Ohne die
login_nonce des anfordernden Browsers nur nach Bestätigung (confirm). Die
Stripe-Mail verknüpft nie (siehe billing/db.py login_verified_email).
Eingelöst wird NUR per POST nach Klick auf "Jetzt anmelden" (Produktentscheidung 02.10.):
Mail-Scanner (Safe Links, Prefetch) rufen Links per GET auf und dürfen den
einmaligen Token nie verbrauchen. GET /api/login/verify verbraucht nichts und
leitet auf die Bestätigungsseite um.

Env: STRIPE_SECRET_KEY, STRIPE_WEBHOOK_SECRET, VOICEHOOK_PUBLIC_URL,
     VOICEHOOK_TOPUP_AMOUNTS_EUR ("10,20,50"), VOICEHOOK_TOPUP_MIN_EUR (10),
     VOICEHOOK_TOPUP_MAX_EUR (200), Preis-Env siehe billing/pricing.py.
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import threading
import time
import urllib.parse
from collections import OrderedDict

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from . import freetier, funnel_store, kundenlernen
from . import lang as ui_lang
from .billing import account_mail, db, founder_bonus, mail, phone, pricing, stripe_api

logger = logging.getLogger("voicehook.billing")

router = APIRouter()

WALLET_HEADER = "x-wallet-token"
TOPUP_PATH = "/aufladen"
_OFF = {"", "0", "false", "off", "no", "aus"}


def _public_base() -> str:
    return os.environ.get("VOICEHOOK_PUBLIC_URL", "https://voicehook.ai").rstrip("/")


def client_ip(request: Request) -> str:
    """Client-IP hinter Caddy. Das LETZTE X-Forwarded-For-Element hat der nächste
    Proxy (Caddy) selbst gesetzt; frühere Elemente kann der Client fälschen.
    Caddy ohne trusted_proxies (infra/caddy/Caddyfile.tmpl) verwirft eingehende
    X-Forwarded-For-Werte ohnehin, das letzte Element bleibt aber auch dann richtig,
    wenn dort später trusted_proxies gesetzt wird (Review 01.10. #4)."""
    parts = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    if parts:
        return parts[-1]
    return request.client.host if request.client else "unknown"


def remember_lang(acc: str, raw: object) -> None:
    """UI-Sprache der Seite (de/en) am Konto merken: Sprache der Konto-Mails und SMS.
    Unbekanntes/leer: nichts ändern."""
    lg = ui_lang.normalize(raw)
    if lg:
        try:   # Komfort: darf Login/Checkout nie scheitern lassen (DB belegt o. ä.)
            phone.set_lang(acc, lg)
        except Exception as e:  # noqa: BLE001
            logger.warning("[account] lang not stored: %s", type(e).__name__)


def credits_required(mode: str) -> bool:
    name = "VOICEHOOK_REQUIRE_CREDITS_LIVE" if mode == "live" else "VOICEHOOK_REQUIRE_CREDITS_NORMAL"
    return os.environ.get(name, "0").strip().lower() not in _OFF


def wallet_token(request: Request) -> str:
    return request.headers.get(WALLET_HEADER, "").strip()


def logged_in_account(request: Request) -> str | None:
    """Konto zum X-Wallet-Token, NUR wenn es angemeldet ist: bestätigte Mail
    (email_verified_at). Google/GitHub enden im selben Login (login_verified_email),
    setzen also dieselbe Spalte. Ein Token ohne bestätigtes Konto zählt nirgends."""
    return db.verified_account_for_token(wallet_token(request))


def request_account(request: Request) -> str | None:
    """Angemeldetes Konto des Browsers (oder None), siehe logged_in_account."""
    return logged_in_account(request)


def payer_for_call(request: Request, mode: str, ip: str) -> tuple[str | None, list[str] | None]:
    """Wer zahlt einen NEUEN Raum: (Wallet-Konto | None, Gratis-Merkmale | None).

    Reihenfolge (Produktentscheidung 01.10.): erst der Gratis-Euro des Tages, dann das Guthaben.
    Hat der Anfragende heute noch Gratis-Rest, kommen seine Merkmale zurück (der
    Worker zählt sie zuerst herunter); hat er zusätzlich ein Wallet mit Saldo > 0,
    wird der Raum auch daran gebunden, der Worker bucht nach dem Gratis-Teil vom
    Guthaben weiter. Weder Gratis-Rest noch Guthaben -> 402 mit Link zum Aufladen:
      free_limit        Gratis-Kontingent an, heute aufgebraucht (Normal + Live gemeinsam)
      credits_required  Gratis-Kontingent für den Modus aus und
                        VOICEHOOK_REQUIRE_CREDITS_<MODE>=1
    Gratis aus und Gating aus: (None, None), der Call läuft wie bisher ungezählt.
    """
    acc = logged_in_account(request)
    wallet = acc if acc is not None and db.balance_ueur(acc) > 0 else None
    if freetier.enabled(mode):
        # Angemeldet: 1 Gratis-Budget je Konto und Tag (+ IP-Deckel für Mehrfach-Konten);
        # Gast: Browser-ID + IP wie bisher (freetier.identity_keys).
        keys = freetier.identity_keys(request.headers.get(freetier.ANON_HEADER), ip, account=acc)
        st = freetier.free_state(keys, account=acc)  # dieselbe Rechnung wie /api/me und Worker
        if st["exempt"] or st["left_ueur"] > 0:
            return wallet, keys
        if wallet:
            return wallet, None
        kundenlernen.free_limit_at_start(acc, mode, keys)
        raise HTTPException(
            status_code=402,
            detail={"error": "free_limit", "topup_url": TOPUP_PATH,
                    "free_eur_per_day": st["eur_per_day"], "free_min_per_day": st["min_per_day"]},
        )
    if wallet:
        return wallet, None
    if credits_required(mode):
        raise HTTPException(
            status_code=402,
            detail={"error": "credits_required", "topup_url": TOPUP_PATH,
                    "wallet": "empty" if acc else "missing"},
        )
    return None, None


def register_new_room(room: str, mode: str, wallet: str | None, free_keys: list[str] | None,
                      ttl_seconds: int, *, account: str | None = None) -> None:
    """Zuordnungen für den Worker anlegen, VOR dem Dispatch (er liest sie beim Start).
    `account` = Konto des Anfragenden (X-Wallet-Token), damit der Worker die Konto-
    Ausnahme (VH_FREE_EXEMPT_ACCOUNTS) mit derselben Funktion prüft wie der Server.
    Dasselbe `account` ist der Ersteller und damit Inhaber des Raums (db.room_creator)."""
    if account:
        db.set_room_creator(room, account)
    if wallet:
        db.bind_room(room, wallet, mode, ttl_seconds)
    if free_keys is not None:
        freetier.register_room(room, mode, free_keys, account=account)


# ----- Konfiguration für die Seite -------------------------------------------
# Ungefährer Kundenpreis pro Gesprächsstunde (inkl. Marge und MwSt), nur zur
# Anzeige am Normal/Live-Schalter ("ca."). Abgebucht wird immer der echte
# Verbrauch (billing/pricing.py). Die Anzeige kommt aus derselben Formel wie die
# Abbuchung: echte Anbieterkosten je Stunde (USD) x Kurs x Faktor x (1 + MwSt).
# Basis = Messung Produktentscheidung 01.10.2026 (1,70 / 8,80 EUR/h bei Kurs 0,8807, Faktor 3 / 1,5,
# MwSt 19 %) zurückgerechnet auf USD/h:
#   Live:   8,80 / (0,8807 x 1,5 x 1,19) = 5,598 USD/h
#   Normal: 1,70 / (0,8807 x 3 x 1,19)   = 0,5407 USD/h, plus Deepgram-Diarisierung
#           0,0020 $/min x 60 x 0,288 = 0,0346 USD/h (0,288 = Anteil Audio, das das Gate an
#           Deepgram durchlässt: Prod-Logs [gate] bis 09.10.2026, 39 Calls, 2,57 von 8,92 h)
APPROX_USD_PER_HOUR = {"normal": 0.5753, "live": 5.598}


def _approx_default(mode: str) -> float:
    m = "live" if mode == "live" else "normal"
    usd_h = APPROX_USD_PER_HOUR[m]
    return round(usd_h * pricing.usd_eur() * pricing.factor(m) * (1 + pricing.vat_rate()), 2)


def approx_eur_per_hour(mode: str) -> float:
    """Env VOICEHOOK_APPROX_EUR_PER_HOUR_NORMAL / _LIVE; kaputt oder < 0 -> Formel-Default."""
    default = _approx_default(mode)
    name = "VOICEHOOK_APPROX_EUR_PER_HOUR_LIVE" if mode == "live" else "VOICEHOOK_APPROX_EUR_PER_HOUR_NORMAL"
    raw = os.environ.get(name, "").strip().replace(",", ".")
    if not raw:
        return default
    try:
        v = float(raw)
    except ValueError:
        return default
    return round(v, 2) if math.isfinite(v) and v >= 0 else default


@router.get("/api/billing/config")
def billing_config() -> dict:
    from . import llm  # noqa: PLC0415

    return {
        # Delta-Modell aus derselben Quelle wie der Server (VOICEHOOK_LLM_MODEL oder Code-Default);
        # die Startseite zeigt es, statt es fest im HTML zu führen.
        "llm_model": llm.model_name(),
        "currency": "EUR",
        "amounts_eur": pricing.topup_amounts_eur(),
        "min_eur": pricing.min_topup_eur(),
        "max_eur": pricing.max_topup_eur(),
        "checkout_available": stripe_api.configured(),
        "approx_eur_per_hour": {m: approx_eur_per_hour(m) for m in ("normal", "live")},
    }


# ----- Checkout ----------------------------------------------------------------
class CheckoutRequest(BaseModel):
    # float, damit 4,99 als 400 (unter Minimum) ankommt statt als 422; nur ganze Euro.
    amount_eur: float = Field(..., gt=0, le=100_000)
    # Rechnung mit USt-ID nur auf Wunsch (Checkbox auf /aufladen): Stripe berechnet
    # jede erzeugte Rechnung extra, deshalb Standard aus.
    invoice: bool = False
    # UI-Sprache von /aufladen: Sprache der Bestätigungs-Mail nach der Aufladung.
    lang: str | None = Field(None, max_length=16)
    # Funnel (23.10.): aktueller Raum der Seite (Gründer-Bonus-Karte im Call). Ohne Raum gilt der
    # letzte Raum dieses Browsers (X-Anon-Id), sonst "nicht zugeordnet". Entscheidet nichts über Geld.
    room: str | None = Field(None, max_length=128)


# Marker in den Metadaten jeder Session seit der Login-Pflicht. Nur Information für
# das Stripe-Dashboard: der Webhook bucht ausschließlich nach checkout_sessions.
LOGIN_SESSION_KEY = "vh_login"


@router.post("/api/checkout")
def api_checkout(req: CheckoutRequest, request: Request) -> dict:
    """Stripe-Checkout-Session für `amount_eur` (brutto, inkl. MwSt) anlegen.
    Nur angemeldet (Produktentscheidung 05.10.): sonst 401 "login required"."""
    if not stripe_api.configured():
        raise HTTPException(status_code=503, detail="top-up not available yet")
    acc = logged_in_account(request)
    if acc is None:
        raise HTTPException(status_code=401, detail="login required")
    lo, hi = pricing.min_topup_eur(), pricing.max_topup_eur()
    if req.amount_eur != int(req.amount_eur) or not lo <= req.amount_eur <= hi:
        raise HTTPException(status_code=400, detail=f"amount must be a whole number between {lo} and {hi} EUR")
    amount_eur = int(req.amount_eur)
    remember_lang(acc, req.lang)
    base = _public_base()
    metadata = {"vh_amount_eur": str(amount_eur), "vh_account": acc, LOGIN_SESSION_KEY: "1"}
    params: dict = {
        "mode": "payment",
        "locale": "auto",
        "line_items": [{
            "quantity": 1,
            "price_data": {
                "currency": "eur",
                "unit_amount": amount_eur * 100,
                "product_data": {"name": f"voicehook Guthaben {amount_eur} EUR"},
            },
        }],
        "success_url": f"{base}{TOPUP_PATH}?session_id={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{base}{TOPUP_PATH}?topup=cancel",
    }
    if req.invoice:
        params.update(stripe_api.invoice_params())
    row = db.account(acc)
    if row is not None and row["email"]:
        params["customer_email"] = row["email"]  # bestätigte Konto-Mail vorbelegen
    params["metadata"] = metadata
    try:
        session = stripe_api.create_checkout_session(params)
    except stripe_api.StripeError as e:
        logger.error("[billing] checkout create failed: %s", e)
        raise HTTPException(status_code=502, detail="payment provider error") from e
    sid = session.get("id")
    if not isinstance(sid, str) or not sid:
        logger.error("[billing] checkout without session id")
        raise HTTPException(status_code=502, detail="payment provider error")
    db.register_checkout(sid, acc, amount_eur * 100, room=_funnel_room(req.room, request))  # nur Konto zählt im Webhook
    logger.info("[billing] checkout %s %s EUR", sid, amount_eur)
    kundenlernen.capture(acc, "checkout_started", {"amount_cents": amount_eur * 100}, src_checkout=sid)
    return {"url": session.get("url"), "session_id": sid}


def _funnel_room(room: str | None, request: Request) -> str | None:
    """Raum, dem eine Aufladung im Funnel zugeordnet wird: der mitgeschickte Raum, wenn er ein
    Funnel-Etikett hat, sonst der letzte Raum dieses Browsers (X-Anon-Id, freetier) der letzten
    TOPUP_LOOKBACK_DAYS. Kein Konto, nichts gespeichert außer dem Raum an der Session. Fehler -> None."""
    from . import admin_funnel  # noqa: PLC0415

    try:
        r = (room or "").strip()
        if r and _ROOM_RE.match(r) and funnel_store.is_labeled(r):
            return r
        since = time.time() - admin_funnel.TOPUP_LOOKBACK_DAYS * 86400
        last = freetier.last_room_of_browser(request.headers.get(freetier.ANON_HEADER), since)
        return last if last and funnel_store.is_labeled(last) else None
    except Exception as e:  # noqa: BLE001  Funnel bricht nie den Checkout ab
        logger.warning("[funnel] checkout room failed: %s", type(e).__name__)
        return None


def _funnel_topup(sid: str) -> None:
    """Nach neuer Gutschrift: Stufe "topup" am zugeordneten Raum, sonst Tagessumme
    "nicht zugeordnet". Ausnahme-Konten zählen nicht. Wirft nie."""
    try:
        if freetier.account_exempt(db.checkout_owner(sid)):
            return
        room = db.checkout_room(sid)
        if not (room and funnel_store.mark(room, "topup")):
            funnel_store.count_unassigned("topup")
    except Exception as e:  # noqa: BLE001
        logger.warning("[funnel] topup mark failed: %s", type(e).__name__)


def _learn_balance(sid: object) -> int | None:
    """Guthaben des Checkout-Kontos VOR der Gutschrift (nur für kundenlernen topup_paid).
    Aus = kein DB-Zugriff. Wirft nie."""
    if not kundenlernen.enabled() or not isinstance(sid, str) or not sid:
        return None
    try:
        owner = db.checkout_owner(sid)
        return db.balance_ueur(owner) if owner else None
    except Exception as e:  # noqa: BLE001
        logger.warning("[kundenlernen] balance read failed: %s", type(e).__name__)
        return None


def _learn_topup(sid: str, amount_cents: int, balance_before: int | None) -> None:
    """Nach neuer Gutschrift: topup_paid mit laufender Nummer der Aufladung. Wirft nie."""
    if not kundenlernen.enabled():
        return
    try:
        owner = db.checkout_owner(sid)
        conn = db.connect()
        try:
            nth = int(conn.execute("SELECT COUNT(*) FROM stripe_sessions WHERE account_id = ?",
                                   (owner,)).fetchone()[0])
        finally:
            conn.close()
        kundenlernen.capture(owner, "topup_paid", {"amount_cents": amount_cents, "nth_topup": nth,
                                                   "balance_before_ueur": balance_before},
                             src_checkout=sid)
    except Exception as e:  # noqa: BLE001
        logger.warning("[kundenlernen] topup failed: %s", type(e).__name__)


@router.get("/api/checkout/status")
def api_checkout_status(session_id: str, request: Request) -> dict:
    """Rückkehr von Stripe: ist die Session schon gutgeschrieben? Nur für das
    angemeldete Konto, für das die Session angelegt wurde (sonst 404, verrät nichts).
    {"credited": false} = Webhook noch nicht da, die Seite fragt erneut."""
    acc = logged_in_account(request)
    if acc is None:
        raise HTTPException(status_code=401, detail="login required")
    if len(session_id) > 255 or db.checkout_owner(session_id) != acc:
        raise HTTPException(status_code=404, detail="unknown session")
    return {"credited": db.session_credited(session_id), **_wallet_view(acc)}


# ----- Webhook -----------------------------------------------------------------
_PAID_EVENTS = {"checkout.session.completed", "checkout.session.async_payment_succeeded"}
_REVERSAL_EVENTS = {"charge.refunded", "charge.dispute.created"}


def _id_of(v) -> str:  # noqa: ANN001  Stripe liefert IDs oder (expandiert) Objekte
    if isinstance(v, dict):
        v = v.get("id")
    return v if isinstance(v, str) else ""


def _handle_reversal(etype: str, obj: dict) -> dict:
    pi = _id_of(obj.get("payment_intent"))
    oid = obj.get("id") or ""
    if not pi or not oid:
        logger.error("[billing] %s without payment_intent/id, ignored", etype)
        return {"received": True, "ignored": "incomplete"}
    if etype == "charge.refunded":
        res = db.reverse_payment(pi, f"refund:{oid}:{int(obj.get('amount_refunded') or 0)}",
                                 "refund", int(obj.get("amount_refunded") or 0), cumulative=True)
    else:
        res = db.reverse_payment(pi, f"dispute:{oid}", "dispute", int(obj.get("amount") or 0))
    if res["status"] == "reversed" and res["shortfall_ueur"]:
        logger.warning("[billing] %s %s: balance short by %s µEUR (account %s), kept at 0",
                       etype, oid, res["shortfall_ueur"], res["account_id"])
    logger.info("[billing] %s %s -> %s", etype, oid, res["status"])
    return {"received": True, "reversal": res["status"]}


@router.post("/api/stripe/webhook")
async def api_stripe_webhook(request: Request, background: BackgroundTasks) -> dict:
    """Gutschrift bei bezahlter Checkout-Session. Signatur Pflicht, idempotent je Session."""
    secret = stripe_api.webhook_secret()
    if not secret:
        raise HTTPException(status_code=503, detail="webhook not configured")
    payload = await request.body()
    try:
        event = stripe_api.verify_signature(payload, request.headers.get("stripe-signature", ""), secret)
    except stripe_api.SignatureError as e:
        logger.warning("[billing] webhook rejected: %s", e)
        raise HTTPException(status_code=400, detail="invalid signature") from e

    etype = event.get("type", "")
    s = (event.get("data") or {}).get("object") or {}
    if etype in _REVERSAL_EVENTS:
        return _handle_reversal(etype, s)
    if etype not in _PAID_EVENTS:
        return {"received": True, "ignored": etype}
    sid = s.get("id")
    if s.get("payment_status") != "paid":  # z. B. SEPA: erst async_payment_succeeded
        return {"received": True, "ignored": "not_paid"}
    if (s.get("currency") or "").lower() != "eur":
        logger.error("[billing] session %s has currency %r, not crediting", sid, s.get("currency"))
        return {"received": True, "ignored": "currency"}
    amount = int(s.get("amount_total") or 0)
    if not isinstance(sid, str) or not sid or amount <= 0:
        logger.error("[billing] ALARM session %r incomplete (amount=%s), NOT credited", sid, amount)
        return {"received": True, "ignored": "incomplete"}
    meta_acc = (s.get("metadata") or {}).get("vh_account")
    balance_before = _learn_balance(sid)
    try:
        # Konto NUR aus checkout_sessions (von uns angelegt), nie aus den Metadaten.
        granted = db.record_stripe_session(sid, amount,
                                           payment_intent=_id_of(s.get("payment_intent")) or None,
                                           founder_bonus=founder_bonus.terms())
    except db.UnknownSessionError:
        logger.error("[billing] ALARM session %s paid but not created by us, NOT credited", sid)
        return {"received": True, "ignored": "unknown_session"}
    except db.UnknownAccountError as e:
        logger.error("[billing] ALARM session %s: account %s missing or not verified, NOT credited",
                     sid, e)
        return {"received": True, "ignored": "unknown_account"}
    owner = db.checkout_owner(sid)
    if meta_acc and meta_acc != owner:
        logger.error("[billing] ALARM session %s metadata account %r != checkout owner %s;"
                     " credited to owner only", sid, meta_acc, owner)
    logger.info("[billing] session %s %s (%s cents)", sid, "credited" if granted else "duplicate", amount)
    if granted:
        _funnel_topup(sid)
        _learn_topup(sid, amount, balance_before)
    # Bestätigungs-Mail nach der Antwort an Stripe. Auch bei "duplicate": mail_log sorgt für
    # höchstens eine Mail je Session; schlug sie fehl, holt eine erneute Zustellung desselben
    # Events (z. B. "Resend" im Stripe-Dashboard) sie nach. Stripe selbst wiederholt nach 200 nicht.
    background.add_task(account_mail.send_topup, sid)
    return {"received": True, "credited": granted, "duplicate": not granted}


# ----- Gründer-Bonus: Karte nach dem ersten Agent-Call ----------------------------
_ROOM_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


def note_agent_join(room: str) -> None:
    """Externer Agent tritt bei (server.py, Operator-Join): ersten Agent-Raum des Kontos
    merken, dem der Raum gehört (Gratis-Raum mit Konto oder Wallet-Raum). Gast-Raum: nichts.
    Fehler brechen den Join nie ab."""
    try:
        acc = freetier.room_account(room)
        if acc is None:
            b = db.room_binding(room)
            acc = b[0] if b else None
        if acc is not None:
            db.note_first_agent_call(acc, room)
    except Exception as e:  # noqa: BLE001
        logger.warning("[bonus] note agent join failed: %s", type(e).__name__)


@router.get("/api/bonus/offer")
def api_bonus_offer(room: str, request: Request) -> dict:
    """Karte "+50 % auf die erste Aufladung" direkt nach dem ersten erfolgreichen Agent-Call.
    show=true nur wenn: Bonus gültig (billing/founder_bonus.py), in `room` war ein externer
    Agent, das Konto (falls angemeldet) hat nie aufgeladen und `room` ist sein ERSTER
    Agent-Raum. Gäste: die Seite zeigt die Karte höchstens einmal je Browser (localStorage).
    Nur lesen, nie buchen. Keine Inhalte, kein Log."""
    if not _ROOM_RE.match(room or ""):
        raise HTTPException(status_code=400, detail="bad room")
    acc = logged_in_account(request)
    had_agent = funnel_store.has_stage(room, "agent")
    show = founder_bonus.eligible(acc) and had_agent
    if show and acc is not None:
        show = db.first_agent_room(acc) == room
    if not show:
        return _plain_offer(room, acc, request) if had_agent else {"show": False}
    keys = freetier.identity_keys(request.headers.get(freetier.ANON_HEADER), client_ip(request), account=acc)
    try:
        st = freetier.free_state(keys, account=acc)
        free_min_left = int(st["min_left"]["normal"])
    except Exception:  # noqa: BLE001  Rest unbekannt: Karte ohne Restminuten
        free_min_left = None
    amounts = pricing.topup_amounts_eur()
    return {
        "show": True,
        "pct": founder_bonus.pct(),
        "last_day": founder_bonus.last_day().isoformat(),
        "free_min_left": free_min_left,
        "example": founder_bonus.example(amounts, approx_eur_per_hour("normal")),
        "logged_in": acc is not None,
        "checkout_available": stripe_api.configured(),
        "topup_url": TOPUP_PATH,
    }


def _plain_offer(room: str, acc: str | None, request: Request) -> dict:
    """Karte nach dem ersten Agent-Call OHNE Rabatt, wenn der Gründer-Bonus abgelaufen ist (07.12.2026:
    Stichtag 31.10. vorbei, seit 01.11. kam nach einem gelungenen Agent-Call gar keine Aufforderung mehr;
    7 Tage bis 06.12.: 3 Agent-Calls über 1 Minute, 0 Konten, 0 Aufladungen). Gleiche Regeln wie die
    Bonus-Karte: nie nach einer Aufladung, mit Konto nur im ERSTEN Agent-Raum, Gäste einmal je Browser
    (Seite). Bonus per Schalter aus (VOICEHOOK_FOUNDER_BONUS=0) heißt weiter: keine Karte."""
    if not founder_bonus.enabled() or founder_bonus.active():
        return {"show": False}   # aus, oder Bonus läuft und dieses Konto bekommt ihn nicht
    if acc is not None:
        try:
            if db.has_topped_up(acc) or db.first_agent_room(acc) != room:
                return {"show": False}
        except Exception:  # noqa: BLE001  Lesefehler: lieber keine Karte
            return {"show": False}
    keys = freetier.identity_keys(request.headers.get(freetier.ANON_HEADER), client_ip(request), account=acc)
    try:
        free_min_left = int(freetier.free_state(keys, account=acc)["min_left"]["normal"])
    except Exception:  # noqa: BLE001
        free_min_left = None
    return {
        "show": True,
        "bonus": False,
        "free_min_left": free_min_left,
        "min_topup_eur": pricing.min_topup_eur(),
        "logged_in": acc is not None,
        "checkout_available": stripe_api.configured(),
        "topup_url": TOPUP_PATH,
    }


# ----- Wallet ------------------------------------------------------------------
def _wallet_view(acc: str) -> dict:
    """Saldo-Ansicht. Bewusst OHNE E-Mail: das Konto ist das Wallet, nicht die Adresse."""
    row = db.account(acc)
    bal = int(row["balance_ueur"]) if row else 0
    return {
        "balance_eur": pricing.ueur_to_eur(bal),
        "currency": "EUR",
        "can_call": bal > 0,
    }


def mask_email(email: str) -> str | None:
    """o***@n***.ai: genug zum Wiedererkennen, nicht genug zum Abschreiben."""
    local, _, domain = (email or "").partition("@")
    if not local or not domain:
        return None
    host, dot, tld = domain.rpartition(".")
    if not host:
        host, dot, tld = domain, "", ""
    return f"{local[0]}***@{host[0]}***{dot}{tld}"


@router.get("/api/wallet")
def api_wallet(request: Request) -> dict:
    """Saldo. Nur angemeldet (X-Wallet-Token eines bestätigten Kontos)."""
    acc = logged_in_account(request)
    if acc is None:
        raise HTTPException(status_code=401, detail="wallet token required")
    return _wallet_view(acc)


class NameRequest(BaseModel):
    name: str = Field("", max_length=400)   # Grenze prüft chip.check_label (22 Grapheme, 422)


@router.post("/api/me/name")
def api_me_name(req: NameRequest, request: Request) -> dict:
    """Anzeigename des Kontos (Produktentscheidung 10.10.): optional, höchstens 22 Grapheme wie das
    Chip-Label (sonst 422, nie gekürzt), "" löscht. Nur angemeldet (401). Der Server setzt
    ihn beim nächsten Token dieses Browsers als LiveKit-Name: Delta, Agenten und
    decision.by zeigen ihn. Nie geloggt (nur Länge)."""
    from . import chip  # noqa: PLC0415
    from . import server as srv  # noqa: PLC0415

    acc = logged_in_account(request)
    if acc is None:
        raise HTTPException(status_code=401, detail="login required")
    name = srv.clean_label(req.name)
    try:
        chip.check_label(name)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"name: max {chip.LABEL_MAX} characters, nothing is cut") from None
    db.set_display_name(acc, name or None)
    logger.info("[account] display_name set len=%d", len(name))
    return {"ok": True, "display_name": name or None}


@router.post("/api/logout")
def api_logout(request: Request) -> dict:
    """Abmelden auf diesem Gerät: widerruft genau das Token aus X-Wallet-Token.
    Immer 200 (ohne/unbekanntes Token: no-op, revoked false). Andere Geräte
    desselben Kontos bleiben angemeldet."""
    revoked = db.revoke_wallet_token(wallet_token(request) or None)
    if revoked:
        logger.info("[logout] wallet token revoked")
    return {"ok": True, "revoked": revoked}


# ----- Magic-Link-Login -----------------------------------------------------------
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
# Ratenlimits Magic-Link (Re-Review PR #93):
#   je IP-Bucket (IPv4 voll, IPv6 /64)      5 in 10 min
#   je Adresse + IP-Bucket                  3 in 15 min
#   je Adresse (alle IPs zusammen)         10 in 60 min
# Ein Angreifer aus fremden Netzen sperrt damit die Adresse höchstens eine Stunde,
# nicht mit 3 Anfragen; das Opfer aus seinem eigenen Netz kommt bis dahin durch.
LOGIN_IP_LIMIT, LOGIN_IP_WINDOW = 5, 600
LOGIN_MAIL_IP_LIMIT, LOGIN_MAIL_IP_WINDOW = 3, 900
LOGIN_MAIL_LIMIT, LOGIN_MAIL_WINDOW = 10, 3600
LOGIN_HITS_MAX = 10_000
# LRU statt clear(): wer die Tabelle mit neuen Schlüsseln flutet, verdrängt nur die
# am längsten unbenutzten, setzt aber nicht alle Limits auf einmal zurück.
_LOGIN_HITS: OrderedDict[str, list[float]] = OrderedDict()
_LOGIN_LOCK = threading.Lock()


def _login_rate_take(rules: list[tuple[str, int, float]]) -> bool:
    """Alle Limits (key, limit, window) prüfen; nur wenn ALLE frei sind, zählt die
    Anfrage bei allen (atomar). Eine abgelehnte Anfrage verbraucht nichts."""
    now = time.time()
    with _LOGIN_LOCK:
        fresh = {}
        for key, limit, window in rules:
            hits = [t for t in _LOGIN_HITS.get(key, []) if now - t < window]
            fresh[key] = hits
            if len(hits) >= limit:
                ok = False
                break
        else:
            ok = True
        for key, hits in fresh.items():
            if ok:
                hits.append(now)
            _LOGIN_HITS[key] = hits
            _LOGIN_HITS.move_to_end(key)
        while len(_LOGIN_HITS) > LOGIN_HITS_MAX:
            _LOGIN_HITS.popitem(last=False)
        return ok


def _login_rate_give_back(rules: list[tuple[str, int, float]]) -> None:
    """Anfrage zählt doch nicht (Mail-Versand fehlgeschlagen): je Schlüssel den
    jüngsten Eintrag wieder entfernen."""
    with _LOGIN_LOCK:
        for key, _limit, _window in rules:
            hits = _LOGIN_HITS.get(key)
            if hits:
                hits.pop()


def _login_rules(email: str, ip: str) -> list[tuple[str, int, float]]:
    bucket = freetier.ip_bucket(ip)
    mail_h = hashlib.sha256(email.encode()).hexdigest()
    mail_ip_h = hashlib.sha256(f"{email}|{bucket}".encode()).hexdigest()
    return [
        ("ip:" + bucket, LOGIN_IP_LIMIT, LOGIN_IP_WINDOW),
        ("mailip:" + mail_ip_h, LOGIN_MAIL_IP_LIMIT, LOGIN_MAIL_IP_WINDOW),
        ("mail:" + mail_h, LOGIN_MAIL_LIMIT, LOGIN_MAIL_WINDOW),
    ]


def login_link(token: str, *, desk: bool = False, next_path: str | None = None) -> str:
    """Link in der Mail. Token im Fragment: Mail-Scanner, die Links vorab abrufen,
    sehen es nie; die Seite liest es, zeigt "Jetzt anmelden" und löst es erst nach
    dem Klick per POST /api/login/verify ein.
    desk=True (Handy-Weiche, Paket A 22.10.): vom Handy angefordert, um am Rechner
    weiterzumachen. Der Link führt über /login (gleiches Einlösen, auf einem anderen
    Gerät mit Bestätigung) zurück auf die Startseite, wo "Deine KI hinzufügen" wartet.
    next_path (von /login?next=…, z. B. /oauth/authorize): geprüft mit
    oauth_routes.safe_next; gültig -> /login?next=<…>#login=<token>, /login leitet
    nach dem Einlösen dorthin weiter. Ungültig oder leer -> bisheriges Ziel."""
    if desk:
        return f"{_public_base()}{LOGIN_CONFIRM_PATH}?next=/#login={token}"
    if next_path:
        from .oauth_routes import DEFAULT_NEXT, _login_url, safe_next  # noqa: PLC0415 (Zyklus)
        nxt = safe_next(next_path)
        if nxt != DEFAULT_NEXT:
            return f"{_public_base()}{_login_url(nxt, 'login=' + token)}"
    return f"{_public_base()}{TOPUP_PATH}#login={token}"


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    lang: str | None = Field(None, max_length=16)   # UI-Sprache der Seite: Sprache der Mail
    desk: bool = False   # Handy-Weiche: Link zum Öffnen am Rechner (Text + Ziel "/"), sonst gleich
    next: str | None = Field(None, max_length=1000)   # Ziel nach dem Einlösen (geprüft in login_link)


@router.post("/api/login")
def api_login(req: LoginRequest, request: Request) -> dict:
    """Login-Link an `email` schicken. Antwort immer gleich, egal ob es zu der
    Adresse ein Konto gibt (sonst ließe sich abfragen, wer Kunde ist)."""
    if not mail.configured():
        raise HTTPException(status_code=503, detail="login_unavailable")
    email = db.normalize_email(req.email)
    if not _EMAIL_RE.match(email):
        raise HTTPException(status_code=400, detail="invalid_email")
    rules = _login_rules(email, client_ip(request))
    if not _login_rate_take(rules):
        raise HTTPException(status_code=429, detail="rate_limited")
    # Wallet des anfordernden Browsers an den Link binden (Login-CSRF, PR #93):
    # nur genau dieses Wallet darf beim Einlösen verknüpft werden. Die Nonce bekommt
    # nur dieser Browser; ohne sie verlangt verify eine Bestätigung (Rest-CSRF).
    token, nonce = db.create_login_link(email, requester_token=wallet_token(request) or None)
    # Kein Konto zu der Adresse: derselbe Link bestätigt sie und legt das Konto an (Text
    # sagt das). Die Antwort bleibt gleich, verrät also weiter nicht, wer Kunde ist.
    first = not db.has_verified_account(email)
    try:
        mail.send(email, mail.login_message(login_link(token, desk=req.desk, next_path=req.next),
                                            db.LOGIN_TTL_S // 60,
                                            lang=ui_lang.normalize(req.lang) or ui_lang.DEFAULT, first=first,
                                            desk=req.desk))
    except mail.MailError as e:
        _login_rate_give_back(rules)  # Fehlversuch zählt nicht gegen die Limits
        logger.error("[login] mail send failed: %s", e)
        raise HTTPException(status_code=502, detail="mail_failed") from e
    logger.info("[login] link sent")
    return {"sent": True, "expires_in": db.LOGIN_TTL_S, "login_nonce": nonce}


class LoginVerifyRequest(BaseModel):
    """Body von POST /api/login/verify. Token nie in der URL (History, Referer, Logs)."""
    token: str = Field(..., min_length=1, max_length=1000)
    nonce: str | None = Field(None, max_length=1000)
    confirm: bool = False
    lang: str | None = Field(None, max_length=16)   # UI-Sprache der einlösenden Seite


LOGIN_CONFIRM_PATH = "/login"


@router.get("/api/login/verify")
def api_login_verify_get(token: str | None = None) -> RedirectResponse:
    """Alte bzw. direkt aufgerufene GET-Links: verbrauchen NIE etwas (Mail-Scanner,
    Prefetch). 303 auf die Bestätigungsseite mit dem Token im Fragment; dort löst
    erst der Klick auf "Jetzt anmelden" per POST ein. Ohne Token nur /login."""
    loc = LOGIN_CONFIRM_PATH
    if token and len(token) <= 200:
        loc += "#login=" + urllib.parse.quote(token, safe="")
    return RedirectResponse(loc, status_code=303, headers={
        "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"})


@router.post("/api/login/verify")
def api_login_verify(req: LoginVerifyRequest, request: Request, background: BackgroundTasks):  # noqa: ANN201
    """Magic-Link einlösen (einmal, 15 min) -> Wallet-Token für das Konto mit dieser
    jetzt bestätigten Adresse. Nur per POST (Klick auf "Jetzt anmelden").

    nonce = login_nonce aus der Antwort von POST /api/login. Fehlt sie oder passt
    sie nicht (Link in einem anderen Browser geöffnet, z. B. ein vom Angreifer an
    SEINE Adresse angeforderter Link), wird der Link NICHT verbraucht: 409
    {"error": "confirm_required", "email_masked": ...}; die Seite fragt "Anmelden
    als <maske>?" und schickt bei Ja erneut mit confirm=true (Login auf anderem
    Gerät). Ein Wallet dieses Browsers wird nie verknüpft (seit 05.10. gibt es
    keine anonymen Wallets mehr, siehe billing/db.py login_verified_email)."""
    link = db.consume_login_link(req.token, nonce=req.nonce, confirm=req.confirm)
    if link is None:
        raise HTTPException(status_code=400, detail="invalid_or_expired")
    if link.status == "confirm_required":
        return JSONResponse(status_code=409, content={
            "error": "confirm_required", "email_masked": mask_email(link.email)})
    acc, wallet, created = db.login_verified_email_ex(link.email)
    remember_lang(acc, req.lang)
    logger.info("[login] verified account %s%s", acc, " (new)" if created else "")
    kundenlernen.logged_in(acc, created, req.token)
    if created:   # Willkommens-Mail genau einmal je Konto (mail_log), nach der Antwort
        background.add_task(account_mail.send_welcome, acc)
    return {"wallet_token": wallet, "email_verified": True,
            "email_masked": mask_email(link.email), **_wallet_view(acc)}


# ----- Zahler im laufenden Call (Produktentscheidung 10.10., F4GS) -----------------------------------
# Es zahlt, wer den Link öffnet (erste Bindung). Ein später beitretender angemeldeter Mensch
# wird NIE still belastet: erst sein Klick auf "Mit meinem Guthaben weitermachen" (60-s-
# Vorwarnung) bindet den Raum an sein Wallet. Ausnahme-Konten (VH_FREE_EXEMPT_ACCOUNTS)
# binden still, das kostet niemanden etwas. Nur Menschen, die gerade im Raum sind.
class RoomPayRequest(BaseModel):
    room: str = Field(min_length=1, max_length=128)
    identity: str = Field(min_length=1, max_length=128)
    exempt_only: bool = False  # stiller Aufruf beim Beitritt: nur das Ausnahme-Konto binden


@router.post("/api/room/pay")
async def room_pay(req: RoomPayRequest, request: Request) -> dict:
    import asyncio  # noqa: PLC0415

    from . import server as srv  # noqa: PLC0415
    from .humans import is_human  # noqa: PLC0415

    acc = await asyncio.to_thread(logged_in_account, request)
    if acc is None:
        raise HTTPException(status_code=401, detail="login required")
    room = req.room.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,128}", room):
        raise HTTPException(status_code=400, detail="invalid room")
    has_free = await asyncio.to_thread(freetier.room_keys, room)
    bound = await asyncio.to_thread(db.room_binding, room)
    if has_free is None and bound is None:
        raise HTTPException(status_code=404, detail="unknown room")
    parts = await asyncio.to_thread(srv._lk_participants, room)
    if parts is None:
        raise HTTPException(status_code=503, detail="room not readable, retry in 2 s")
    if not any(p.get("identity") == req.identity and is_human(req.identity, p.get("kind"), p.get("attributes") or {})
               for p in parts):
        raise HTTPException(status_code=403, detail="not in this call")
    if await asyncio.to_thread(freetier.account_exempt, acc):
        if has_free is not None:
            await asyncio.to_thread(freetier.set_room_account, room, acc)
        logger.info("[room-pay] room=%s kind=exempt", room)
        return {"ok": True, "kind": "exempt"}
    if req.exempt_only:
        return {"ok": True, "kind": "none"}
    if bound is not None:
        if bound[2] == "active" and bound[0] == acc:
            return {"ok": True, "kind": "wallet"}
        raise HTTPException(status_code=409, detail="this call is already paid by someone else")
    if await asyncio.to_thread(db.balance_ueur, acc) <= 0:
        raise HTTPException(status_code=402, detail={"error": "credits_required", "topup_url": TOPUP_PATH})
    mode = srv._room_mode(room)
    if not await asyncio.to_thread(db.bind_room, room, acc, mode, srv.CALL_LEASE_S):
        raise HTTPException(status_code=409, detail="this call is already paid by someone else")
    logger.info("[room-pay] room=%s kind=wallet mode=%s", room, mode)
    await asyncio.to_thread(_funnel_login, room, acc)
    return {"ok": True, "kind": "wallet"}


def _funnel_login(room: str, acc: str) -> None:
    """Funnel: Konto am Raum = Stufe login (signup, wenn das Konto jünger ist). Läuft nach dem
    Binden des Wallets: ein Fehler hier darf nie zu einem 500 führen (wie funnel_event)."""
    from . import admin_funnel  # noqa: PLC0415

    try:
        funnel_store.mark_login(room, acc, account_created=admin_funnel.account_created_ts(acc))
    except Exception as e:  # noqa: BLE001
        logger.warning("[funnel] room-pay login mark failed: %s", type(e).__name__)
