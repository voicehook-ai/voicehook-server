"""Kosten-Ledger je Call (Billing-Audit Punkt 5, 09.10.2026).

Jeder Call hat genau EINE Zeile in billing.sqlite, Tabelle call_ledger (laufend fortgeschrieben,
beim Ende endgültig, siehe "Zwischenstand" unten)
(Schema in db.py, CREATE TABLE IF NOT EXISTS). Auch Owner-, Operator- und Gratis-Räume:
genau dort gab es vorher keine Kostenspur, weil usage nur Wallet-Abbuchungen kennt.

Keine zweite Rechenlogik: Mengen und USD kommen aus dem CostMeter des Workers
(live.metric_basis / live.metric_cost_usd, dieselbe Summe wie die Kostenanzeige),
Kundenpreis aus billing_pricing.charge_ueur, Wallet-Abbuchung aus usage. Zusätzlich
gezählt werden hier nur Mengen, die der Meter nicht getrennt führt:
    summarizer_tokens   Anteil des Verlaufs-Zusammenfassers an llm_in + llm_out
    live_in_cached      gecachte Live-Input-Tokens (Teilmenge von live_in_audio,
                        abgerechnet wie Audio-Input, live.live_cost_usd)
Gesprochene Sekunden des Menschen (human_speech_s) = SpeechGate.passed_s (nur Normal
mit Gate, sonst NULL).

Datenschutz: keine Transkripte, keine E-Mails. account_id wie in usage (Konto-ID,
keine Adresse). Ein Schreibfehler blockiert nie den Call-Abbau (write() wirft nie).

Zwischenstand je <= 30 s (Vorfall 20.10.2026, Job AJ_cEzdL4joJLyp, 27-min-Live-Call):
die Zeile entstand vorher NUR beim Call-Ende. Ein Deploy-SIGKILL (voicehook-release
clear_color, nach VH_DRAIN_GRACE) ließ keinen Ende-Pfad mehr laufen -> keine Zeile.
Jetzt schreibt der Worker die Zeile schon beim Start und dann alle checkpoint_seconds()
(Default 30 s) sowie beim Eintreffen eines ablösenden Deltas (handover before) als
end_reason='running' (checkpoint). Das Ende überschreibt sie (write). Gleicher
Schlüssel UNIQUE(room, job): beliebig oft wiederholbar, nie eine zweite Zeile; ein
Zwischenstand überschreibt nie ein Ende und nie einen neueren Zwischenstand
(duration_s steigt monoton). ended_at einer laufenden Zeile = Zeit des letzten
Zwischenstands. Telefonspalten (sip_*) fasst der Zwischenstand nie an.
Wallet und Gratis-Topf bucht der Worker unverändert JE KOSTENEREIGNIS (settle_cost),
nicht hier: die Zeile ist Beleg, keine zweite Abbuchung.
Aufräumen: close_stale() setzt 'running'-Zeilen ohne Zwischenstand seit stale_seconds()
(Default 120 s) auf 'killed', die Beträge bleiben der letzte Stand (Job-Prozess-Start
und höchstens einmal je Minute aus jedem laufenden Call).

Handover und Kostenanzeige (21.10.2026, Raum onyx-calm-lumen-G3AW): ein Deploy-Handover
gibt dem Call einen neuen Job und damit eine neue Zeile. Die Abrechnung bleibt je Job, die
Anzeige im Browser zählt je Call (call_billed_before: Summe der anderen Jobs desselben
Raums seit seiner Anlegezeit). Die Zeitlücke zwischen den Zeilen beim Handover (ended_at
der alten bis started_at der neuen, ca. 15 bis 20 s) ist KEINE Abrechnungslücke: abgerechnet
wird Verbrauch (STT-Sekunden, TTS-Zeichen, Tokens), nicht Wanduhrzeit. Solange kein Job eine
Session hat, entsteht kein Verbrauch. ended_at der alten Zeile ist ihr letzter Zwischenstand
(beim Eintreffen des neuen Deltas), danach kommt der SIGKILL ohne Ende-Pfad. Verbrauch des
alten Jobs zwischen diesem Zwischenstand und dem SIGKILL bucht settle_cost trotzdem je
Ereignis (Wallet/Gratis-Topf); nur seine Zeile und damit die Anzeigebasis fehlen um diesen
Rest (höchstens ein Takt). So gewollt, nicht geändert.

Aufbewahrung (Produktentscheidung 09.10.2026, #220): Zeilen, deren Call vor mehr als 13 Monaten
endete, werden gelöscht (purge_old). Kein eigener Timer-Dienst: höchstens einmal je
UTC-Tag und Prozess, beim Start des HTTP-Dienstes und nach jedem Ledger-Schreiben im
Worker (purge_old_daily, idempotent, Log nur die Anzahl). Buchhaltungsbelege bleiben
unberührt: usage (Wallet-Abbuchungen), stripe_sessions, checkout_sessions, reversals.
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from . import db

logger = logging.getLogger("voicehook.ledger")

RETENTION_MONTHS = 13
_PURGE_LOCK = threading.Lock()
_purged_day: str | None = None  # UTC-Tag des letzten Löschlaufs in diesem Prozess

RUNNING = "running"  # end_reason eines Zwischenstands (Call läuft noch)
KILLED = "killed"    # end_reason nach close_stale: Job ohne Ende-Pfad weg (SIGKILL, Absturz)
DEFAULT_CHECKPOINT_S = 30.0
MAX_CHECKPOINT_S = 30.0  # nach einem SIGKILL fehlen höchstens so viele Sekunden
DEFAULT_STALE_S = 120.0
STALE_SWEEP_EVERY_S = 60.0
_STALE_LOCK = threading.Lock()
_stale_swept_at: float | None = None  # monotonic, letzter close_stale-Lauf in diesem Prozess

PAYER_CATEGORIES = ("wallet", "free", "owner", "operator", "review", "anonymous", "exempt_creator")

COLUMNS = (
    "room", "job", "mode", "payer_category", "account_id", "started_at", "ended_at",
    "duration_s", "human_speech_s",
    "stt_audio_s", "tts_chars", "llm_in_tokens", "llm_out_tokens", "llm_total_tokens",
    "summarizer_tokens",
    "live_in_text_tokens", "live_in_audio_tokens", "live_in_cached_tokens",
    "live_out_text_tokens", "live_out_audio_tokens",
    "usd_cost", "prices_as_of", "charged_free_ueur", "charged_wallet_ueur", "billed_ueur",
    "end_reason",
    "sip_ring_s", "sip_talk_s", "sip_usd_est", "sip_billed_ueur",
    "selfhost_tts_s", "selfhost_tts_chars",
)
# Telefonkosten (18.10.2026): fehlen sie in der Zeile (Call ohne Telefon), stehen dort 0.
# Eigene Stimme (22.10.2026): Pod-Sekunden-Anteil und Zeichen vom eigenen Server; ihre Kosten
# stecken in usd_cost/billed_ueur (selfhost_cost.py), tts_chars sind nur noch Google-Zeichen.
_DEFAULTS = {"sip_ring_s": 0.0, "sip_talk_s": 0.0, "sip_usd_est": 0.0, "sip_billed_ueur": 0,
             "selfhost_tts_s": 0.0, "selfhost_tts_chars": 0}


def _env_seconds(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    try:
        v = float(raw) if raw else default
    except ValueError:
        return default
    return v if math.isfinite(v) and v > 0 else default


def checkpoint_seconds() -> float:
    """Takt der Zwischenstände (VH_LEDGER_CHECKPOINT_S), nie über 30 s."""
    return min(_env_seconds("VH_LEDGER_CHECKPOINT_S", DEFAULT_CHECKPOINT_S), MAX_CHECKPOINT_S)


def stale_seconds() -> float:
    """Ab wann eine 'running'-Zeile ohne neuen Zwischenstand als tot gilt (VH_LEDGER_STALE_S),
    mindestens 3 Takte, damit ein lebender Call nie geschlossen wird."""
    return max(_env_seconds("VH_LEDGER_STALE_S", DEFAULT_STALE_S), 3 * checkpoint_seconds())


def payer_category(*, operator: bool, owner: bool, wallet: bool, free: bool,
                   review: bool = False, exempt_creator: bool = False) -> str:
    """Wer trägt den Call (Merkmale wie im Worker: FreeBudget.exempt/owner, WalletCharger).

    review    Review-Demo-Raum mit eigenem Kostentopf (review_room.py)
    exempt_creator  Agent-Call eines ausgenommenen Erstellers, ohne Login geöffnet (#1135, Auflage:
              eigene Kategorie, damit ein durchgereichter Link in der Kostenübersicht auffällt)
    operator  Admin-/Operator-Raum (free_rooms exempt, z. B. call-starten)
    owner     Merkmal/Konto in VH_FREE_EXEMPT_KEYS / VH_FREE_EXEMPT_ACCOUNTS
    wallet    Raum ist an ein Guthaben-Konto gebunden (ggf. mit Gratis-Teil vorneweg)
    free      Gratis-Raum mit Merkmalen des Erstellers
    anonymous nichts davon (z. B. Gratis-Prüfung aus, kein Wallet)
    """
    if review:
        return "review"
    if exempt_creator:
        return "exempt_creator"
    if operator:
        return "operator"
    if owner:
        return "owner"
    if wallet:
        return "wallet"
    if free:
        return "free"
    return "anonymous"


def _n(obj: Any, name: str) -> int:
    return int(getattr(obj, name, 0) or 0) if obj is not None else 0


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def wallet_charged_ueur(room: str, account_id: str | None, since_iso: str) -> int:
    """Tatsächlich vom Wallet abgezogen (usage.charge_ueur) für diesen Raum seit Job-Start."""
    if not account_id:
        return 0
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT COALESCE(SUM(charge_ueur), 0) FROM usage WHERE room = ? AND account_id = ? AND ts >= ?",
            (room, account_id, since_iso),
        ).fetchone()
        return int(row[0] or 0)
    finally:
        conn.close()


def call_billed_before(room: str, job: str, since_iso: str) -> tuple[int, str | None]:
    """Kostenanzeige je Call statt je Job (Handover 21.10.2026, onyx-calm-lumen-G3AW).

    Ein Deploy-Handover oder Redispatch startet im selben Raum einen neuen Job mit eigener
    Zeile (UNIQUE(room, job)). Die Abrechnung bleibt je Job; die Anzeige im Browser addiert
    hier die Kundenpreise (billed_ueur) der anderen Jobs DESSELBEN Calls. Derselbe Call =
    derselbe LiveKit-Raum: Zeilen mit started_at ab `since_iso` (Anlegezeit des Raums).
    Ein beendeter Call löscht seinen Raum, ein neuer Call im selben Slug hat eine neuere
    Anlegezeit und startet bei 0. Liefert (Summe µEUR, frühestes started_at oder None)."""
    if not room or not since_iso:
        return 0, None
    conn = db.connect()
    try:
        row = conn.execute(
            "SELECT COALESCE(SUM(billed_ueur), 0), MIN(started_at) FROM call_ledger"
            " WHERE room = ? AND job != ? AND started_at >= ?",
            (room, job or "", since_iso),
        ).fetchone()
    finally:
        conn.close()
    return int(row[0] or 0), (row[1] or None)


def account_has_call(account_id: str | None) -> bool | None:
    """Hatte dieses Konto schon ein Gespräch? Für /api/me (has_called): die Startseite zeigt
    Angemeldeten "Mit Delta sprechen", solange das hier False ist. Zählt jede Zeile des Kontos
    außer solchen mit gemessener Sprechzeit 0 (human_speech_s = 0). Die Sprechzeit misst nur der
    Normal-Worker (SpeechGate.passed_s): nur dort zählt ein stummer Call nicht (ein stummer
    Testcall soll den Knopf nicht für immer wegnehmen, Produktentscheidung 05.10.). Live und Delta 2 schreiben
    human_speech_s immer NULL: dort zählt die Zeile ab Beginn des Calls als Gespräch (schon der
    Zwischenstand), auch wenn niemand gesprochen hat. Nur lesend. None = kein Konto oder
    Lesefehler (die Seite bleibt dann wie bisher: Knopf aus)."""
    if not account_id:
        return None
    try:
        conn = db.connect()
        try:
            row = conn.execute(
                "SELECT 1 FROM call_ledger WHERE account_id = ?"
                " AND (human_speech_s IS NULL OR human_speech_s > 0) LIMIT 1",
                (account_id,),
            ).fetchone()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001  (/api/me darf daran nie scheitern)
        return None
    return row is not None


class CallLedger:
    """Sammelt je Job die Zusatzmengen und schreibt beim Call-Ende genau eine Zeile."""

    def __init__(self, room: str, mode: str, *, job: str = "", t0: float | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.room = room
        self.mode = mode  # "normal" | "live"
        self.job = job or ""
        self._clock = clock
        self._t0 = clock() if t0 is None else t0
        self.started_at = _now_iso()
        self.summarizer_tokens = 0
        self.live_in_cached = 0
        self.written = False
        self.checkpoints = 0  # geschriebene Zwischenstände (Log/Tests)

    # -- Zusatzmengen (Rest kommt aus dem CostMeter) ----------------------------
    def note_metric(self, m: Any) -> None:
        if type(m).__name__ == "RealtimeModelMetrics":
            self.live_in_cached += _n(getattr(m, "input_token_details", None), "cached_tokens")

    def note_summarizer(self, m: Any) -> None:
        from ..live import llm_out_tokens  # spät: live importiert livekit-Plugins

        if type(m).__name__ == "LLMMetrics":
            self.summarizer_tokens += _n(m, "prompt_tokens") + llm_out_tokens(m)

    # -- Zeile -----------------------------------------------------------------
    def row(self, *, meter: Any, payer: str, account_id: str | None, human_speech_s: float | None,
            charged_free_ueur: int, charged_wallet_ueur: int, billed_ueur: int,
            end_reason: str) -> dict:
        b = getattr(meter, "basis", {}) or {}
        llm_in, llm_out = int(b.get("llm_in_tokens", 0)), int(b.get("llm_out_tokens", 0))
        from ..live import PRICES_AS_OF

        return {
            "room": self.room,
            "job": self.job,
            "mode": self.mode,
            "payer_category": payer,
            "account_id": account_id,
            "started_at": self.started_at,
            "ended_at": _now_iso(),
            "duration_s": round(max(0.0, self._clock() - self._t0), 1),
            "human_speech_s": None if human_speech_s is None else round(float(human_speech_s), 1),
            "stt_audio_s": round(float(b.get("stt_audio_s", 0)), 3),
            "tts_chars": int(b.get("tts_chars", 0)),  # nur Google (Selfhost: eigene Spalten)
            "selfhost_tts_s": round(float(b.get("selfhost_tts_s", 0)), 1),
            "selfhost_tts_chars": int(b.get("selfhost_tts_chars", 0)),
            "llm_in_tokens": llm_in,
            "llm_out_tokens": llm_out,  # inkl. Denk-Tokens (#207)
            "llm_total_tokens": llm_in + llm_out,
            "summarizer_tokens": self.summarizer_tokens,
            "live_in_text_tokens": int(b.get("rt_text_in_tokens", 0)),
            "live_in_audio_tokens": int(b.get("rt_audio_in_tokens", 0)),  # inkl. gecachter
            "live_in_cached_tokens": self.live_in_cached,
            "live_out_text_tokens": int(b.get("rt_text_out_tokens", 0)),  # inkl. Denk-Tokens
            "live_out_audio_tokens": int(b.get("rt_audio_out_tokens", 0)),
            "usd_cost": round(float(getattr(meter, "usd", 0.0) or 0.0), 6),
            "prices_as_of": PRICES_AS_OF,
            "charged_free_ueur": int(charged_free_ueur),
            "charged_wallet_ueur": int(charged_wallet_ueur),
            "billed_ueur": int(billed_ueur),
            "end_reason": end_reason or "unknown",
        }

    def checkpoint(self, build: Callable[[], dict]) -> bool:
        """Zwischenstand (end_reason='running') schreiben, solange das Ende noch nicht
        geschrieben ist. Wiederholbar, wirft nie; Fehler -> Log-Warnung, False."""
        if self.written:
            return False
        try:
            rec = build()
            rec["end_reason"] = RUNNING
            insert(rec)
            self.checkpoints += 1
            logger.debug("[ledger] checkpoint room=%s job=%s usd=%.5f dur=%.1fs",
                         rec["room"], rec["job"], rec["usd_cost"], rec["duration_s"])
            return True
        except Exception as e:  # noqa: BLE001
            logger.warning("[ledger] checkpoint room=%s failed: %r", self.room, e)
            return False

    def write(self, build: Callable[[], dict]) -> bool:
        """Endzeile bauen und schreiben, höchstens einmal je Job; überschreibt den
        Zwischenstand. Wirft nie (Call-Abbau darf an der Buchhaltung nicht hängen);
        Fehler -> Log-Warnung, False."""
        if self.written:
            return False
        self.written = True
        try:
            rec = build()
            insert(rec)
            purge_old_daily()
            logger.info("[ledger] room=%s mode=%s payer=%s usd=%.5f dur=%.1fs reason=%s",
                        rec["room"], rec["mode"], rec["payer_category"], rec["usd_cost"],
                        rec["duration_s"], rec["end_reason"])
        except Exception as e:  # noqa: BLE001
            logger.warning("[ledger] write room=%s failed: %r", self.room, e)
            return False
        try:  # eigenes try: ein Fehler hier (auch beim Import) ändert das Ergebnis oben nie
            from .. import kundenlernen  # noqa: PLC0415

            # Call-Ende im Worker-Job (kein HTTP-Request): begrenzt synchron senden, der Prozess
            # endet gleich danach. Ohne VOICEHOOK_POSTHOG_KEY kehrt das sofort zurück.
            kundenlernen.call_ended(rec, sync_s=kundenlernen.CALL_END_FLUSH_S)
        except Exception as e:  # noqa: BLE001
            logger.warning("[kundenlernen] ledger hook failed: %s", type(e).__name__)
        return True


# Vom Zwischenstand/Ende überschrieben: alles außer Schlüssel, Start und Telefonkosten
# (die addiert add_phone_cost unabhängig auf dieselbe Zeile).
_UPSERT_COLUMNS = tuple(c for c in COLUMNS if c not in ("room", "job", "started_at")
                        and not c.startswith("sip_"))


def insert(rec: dict) -> None:
    """Zeile je (room, job) anlegen oder fortschreiben (idempotent).

    Endzeile (end_reason != 'running'): überschreibt einen Zwischenstand bzw. eine von
    close_stale als 'killed' geschlossene Zeile, nie eine schon geschriebene Endzeile
    (wie früher INSERT OR IGNORE). Zwischenstand: nur über einen offenen Zwischenstand
    mit höchstens gleicher Dauer (nie rückwärts, nie über ein Ende)."""
    cols = ", ".join(COLUMNS)
    marks = ", ".join("?" * len(COLUMNS))
    sets = ", ".join(f"{c} = excluded.{c}" for c in _UPSERT_COLUMNS)
    with db._Tx() as conn:
        conn.execute(
            f"INSERT INTO call_ledger ({cols}) VALUES ({marks})"
            f" ON CONFLICT(room, job) DO UPDATE SET {sets}"
            " WHERE call_ledger.end_reason IN (?, ?)"
            " AND (excluded.end_reason != ? OR excluded.duration_s >= call_ledger.duration_s)",
            (*(rec.get(c, _DEFAULTS.get(c)) for c in COLUMNS), RUNNING, KILLED, RUNNING),
        )


_RUNNING_INDEX_PATHS: set[str] = set()


def _ensure_running_index(conn) -> None:  # noqa: ANN001
    """Teilindex nur über laufende Zeilen: close_stale liest nie die ganze Tabelle.
    Einmal je DB-Datei und Prozess, IF NOT EXISTS (Rollback-sicher, alter Code ignoriert ihn)."""
    key = str(db.db_path())
    if key in _RUNNING_INDEX_PATHS:
        return
    conn.execute("CREATE INDEX IF NOT EXISTS idx_call_ledger_running ON call_ledger(ended_at)"
                 f" WHERE end_reason = '{RUNNING}'")
    _RUNNING_INDEX_PATHS.add(key)


def close_stale(max_age_s: float | None = None, now: datetime | None = None) -> int:
    """'running'-Zeilen ohne Zwischenstand seit `max_age_s` (Default stale_seconds())
    auf 'killed' setzen: der Job ist ohne Ende-Pfad weg (SIGKILL, OOM, Absturz). Beträge
    bleiben der letzte Zwischenstand (höchstens ein Takt fehlt). Liefert die Anzahl."""
    age = stale_seconds() if max_age_s is None else float(max_age_s)
    now = now or datetime.now(UTC)
    cutoff = datetime.fromtimestamp(now.timestamp() - age, UTC).isoformat()
    with db._Tx() as conn:
        _ensure_running_index(conn)
        # end_reason als Literal: nur so nimmt SQLite den Teilindex idx_call_ledger_running
        cur = conn.execute(f"UPDATE call_ledger SET end_reason = ? WHERE end_reason = '{RUNNING}'"
                           " AND ended_at < ?", (KILLED, cutoff))
        n = int(cur.rowcount or 0)
    if n:
        logger.warning("[ledger] %d laufende Zeile(n) ohne Zwischenstand seit %.0f s als killed geschlossen",
                       n, age)
    return n


def close_stale_throttled(*, force: bool = False) -> int | None:
    """close_stale höchstens einmal je STALE_SWEEP_EVERY_S und Prozess (force: sofort).
    None = übersprungen. Wirft nie."""
    global _stale_swept_at
    t = time.monotonic()
    with _STALE_LOCK:
        if not force and _stale_swept_at is not None and t - _stale_swept_at < STALE_SWEEP_EVERY_S:
            return None
        _stale_swept_at = t
    try:
        return close_stale()
    except Exception as e:  # noqa: BLE001
        logger.warning("[ledger] close_stale failed: %r", e)
        return None


def add_phone_cost(room: str, job: str, *, ring_s: float, talk_s: float, usd_est: float,
                   billed_ueur: int) -> bool:
    """Telefonkosten auf die Ledger-Zeile desselben Calls addieren (Agentkosten bleiben in
    ihren Spalten, beides steht in EINER Zeile). True, wenn die Zeile existiert."""
    with db._Tx() as conn:
        cur = conn.execute(
            "UPDATE call_ledger SET sip_ring_s = sip_ring_s + ?, sip_talk_s = sip_talk_s + ?,"
            " sip_usd_est = sip_usd_est + ?, sip_billed_ueur = sip_billed_ueur + ?"
            " WHERE room = ? AND job = ?",
            (float(ring_s), float(talk_s), float(usd_est), int(billed_ueur), room, job or ""),
        )
        return cur.rowcount > 0


def retention_cutoff_iso(now: datetime | None = None, months: int = RETENTION_MONTHS) -> str:
    """Zeitpunkt vor `months` Kalendermonaten (UTC, Tag geklemmt), ISO wie ended_at."""
    import calendar

    now = now or datetime.now(UTC)
    y, m = divmod(now.year * 12 + (now.month - 1) - months, 12)
    m += 1
    d = min(now.day, calendar.monthrange(y, m)[1])
    return now.replace(year=y, month=m, day=d).isoformat()


def purge_old(now: datetime | None = None, months: int = RETENTION_MONTHS) -> int:
    """call_ledger-Zeilen löschen, deren Call vor mehr als `months` Monaten endete.
    Liefert die Anzahl (call_ledger). Idempotent. Seit 18.10.2026 mit derselben Frist:
    phone_calls (Wählversuch begann davor) und erledigte/abgesagte scheduled_calls.
    usage, stripe_sessions, checkout_sessions, reversals bleiben unberührt."""
    cutoff = retention_cutoff_iso(now, months)
    with db._Tx() as conn:
        cur = conn.execute("DELETE FROM call_ledger WHERE ended_at < ?", (cutoff,))
        n = int(cur.rowcount or 0)
        np_ = int(conn.execute("DELETE FROM phone_calls WHERE started_at < ?", (cutoff,)).rowcount or 0)
        ns = int(conn.execute("DELETE FROM scheduled_calls WHERE at < ? AND status IN ('done', 'cancelled')",
                              (cutoff,)).rowcount or 0)
        conn.execute("DELETE FROM selfhost_gpu_overhead WHERE day < ?", (cutoff[:10],))
    logger.info("[ledger] retention: %d Zeilen älter als %d Monate gelöscht (phone_calls %d, scheduled %d)",
                n, months, np_, ns)
    return n


def purge_old_daily(now: datetime | None = None) -> int | None:
    """purge_old höchstens einmal je UTC-Tag und Prozess; None = heute schon gelaufen.
    Wirft nie (Aufräumen darf Start und Call-Abbau nicht blockieren)."""
    global _purged_day
    now = now or datetime.now(UTC)
    day = now.strftime("%Y-%m-%d")
    with _PURGE_LOCK:
        if _purged_day == day:
            return None
        _purged_day = day
    try:
        return purge_old(now)
    except Exception as e:  # noqa: BLE001
        logger.warning("[ledger] retention failed: %r", e)
        return None
