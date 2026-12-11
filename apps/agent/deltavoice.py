"""Stimme im Standardmodus aus dem Burger-Menü (Produktentscheidung 19.10.2026 live im Call).

"Wir haben einen Selektor im Live-Modus für die Stimme, keinen im Burgermenü für den
Standardmodus." Jetzt wählt der Mensch auch im Normal- und Solo-Modus die Stimme:

- Auswahl: die Google-Chirp3-HD-Stimmen der Call-Sprache (opvoice.CHIRP3_HD_VOICES),
  choices() in Anzeige-Reihenfolge (web/voice.html VH_SV_VOICES, Test hält beide gleich,
  fest in der Seite: sofort da, ohne Netz): Deltas Standard (Charon) zuerst,
  dann die Favoriten opvoice.FAVORITE_VOICES (markiert), dann die übrige Rangfolge
  opvoice.AUTO_VOICES. Gesperrte (opvoice.BLOCKED_VOICES) fehlen in der Auswahl.
- Wirkung: die Seite schickt TOPIC_VOICE {voice: "<Kurzname>"|""} an den Worker ("" =
  Standard). Der Worker stellt Deltas Session-TTS um (update_options, wie beim
  Sprachwechsel, kein Reconnect, ab dem nächsten Satz). Solo: das ist die EINE Stimme
  des Calls für den Rest des Calls (sie schlägt den Wunsch des Agenten). Normal: Deltas
  Stimme; ein Operator mit genau dieser Stimme bekommt die nächste freie.
  Die Wahl gilt prozessweit für diesen Job (ein Job = ein Prozess, wie lang.py) und
  überlebt einen Sprachwechsel im Call (gleicher Sprecher, andere Sprache).
- Gemerkt: im Browser (localStorage vh-voice-v1) und, angemeldet, am Konto
  (GET/PUT /api/me/voice, Tabelle user_voice in billing.sqlite).
- Vorhören: feste Clips web/audio/voices/<lang>/<Name>.mp3 ("Hallo, ich bin <Name>." /
  "Hi, I'm <Name>."), nur lokal im Browser, nie im Call (scripts/gen_voice_previews.py).
- Eigene Stimme (experimentell, selfhost_tts.py): nur wenn der Server VOICEHOOK_SELFHOST_TTS_URL
  und _KEY kennt, kommen Kurznamen "self-<id>" dazu (GET /api/voice/experimental liefert sie
  der Seite, sonst leer). Ohne Env lehnt parse() sie ab, alles wie bisher. Google bleibt
  Standard und Rückfall.
Live-Modus (Gemini) hat seine eigene Auswahl (live_voices.py), dort wirkt das hier nicht.
Logs ohne Inhalte, nur der Stimmname.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from . import selfhost_tts
from .opvoice import AUTO_VOICES, BLOCKED_VOICES, CHIRP3_HD_VOICES

log = logging.getLogger("voicehook.deltavoice")

TOPIC_VOICE = "delta.voice"   # Seite -> Worker {voice: "Leda" | ""}
DEFAULT_SHORT = "Charon"      # voice.DEFAULT_TTS_VOICE, Kurzname
_BY_LOWER = {v.lower(): v for v in CHIRP3_HD_VOICES}


def short_of(full: str | None) -> str:
    """"de-DE-Chirp3-HD-Charon" -> "Charon"; sonst unverändert."""
    s = (full or "").strip()
    if selfhost_tts.is_full(s):
        return selfhost_tts.short_of_full(s)
    return s.rsplit("-", 1)[-1] if "-Chirp3-HD-" in s else s


def google_default_short() -> str:
    """Deltas Google-Standard (VOICEHOOK_TTS_VOICE, Default Charon) als Kurzname."""
    import os

    from .voice import DEFAULT_TTS_VOICE

    return short_of(os.environ.get("VOICEHOOK_TTS_VOICE", DEFAULT_TTS_VOICE)) or DEFAULT_SHORT


def default_short() -> str:
    """Deltas Standard-Stimme ohne Wahl als Kurzname: der Google-Standard."""
    return google_default_short()


def choices(default: str | None = None) -> list[str]:
    """Anzeige-Reihenfolge: Standard, Favoriten, übrige Rangfolge; nie gesperrte, nie doppelt."""
    d = default or google_default_short()
    out: list[str] = [d] if d in CHIRP3_HD_VOICES and d not in BLOCKED_VOICES else []
    for v in AUTO_VOICES:
        if v not in out:
            out.append(v)
    return out


def parse(raw: Any) -> str | None:
    """Wahl der Seite prüfen: "" / None = Standard (""), gültiger Kurzname (Groß/klein egal) ->
    kanonischer Name, alles andere (gesperrt, unbekannt, kein Text, voller Name) -> None."""
    if raw is None:
        return ""
    if not isinstance(raw, str) or len(raw) > 40:
        return None
    s = raw.strip()
    if not s:
        return ""
    if selfhost_tts.is_short(s):  # Selfhost-Sprecher: nur mit Server-Env
        # Geklonte Stimme nie über das Menü (kennt kein Konto, Review #914): nur über die Power-Wahl,
        # dort prüft der Worker own_voice.is_own(stimme, konto).
        if not selfhost_tts.is_builtin_short(s):
            return None
        return s.lower() if selfhost_tts.is_available_short(s) else None
    name = _BY_LOWER.get(s.lower())
    if name is None or name in BLOCKED_VOICES:
        return None
    return name


# ----- Wahl im laufenden Job (Worker-Prozess) -------------------------------------------
_chosen: str | None = None


def chosen() -> str | None:
    """Gewählter Kurzname dieses Jobs, None = Standard."""
    return _chosen


def set_chosen(short: str | None) -> str | None:
    """Wahl setzen (None/"" oder Deltas Standard = keine Wahl). Gibt die neue Wahl zurück."""
    global _chosen
    s = (short or "").strip() or None
    _chosen = None if s is None or s == default_short() else s
    return _chosen


def full_for(short: str, lang_code: str) -> str:
    """Kurzname + Sprachcode ("de-DE") -> voller Chirp3-HD-Name (eigene Stimme: Selfhost-Name)."""
    if selfhost_tts.is_short(short):
        return selfhost_tts.full_name(short, lang_code)
    return f"{lang_code}-Chirp3-HD-{short}"


def apply_pick(short: str, voices: Any, session_tts: Any, cur: str | None, *, solo: bool,
               agent: str | None = None) -> str | None:
    """Wahl `short` ("" = Standard) im laufenden Call anwenden (worker._on_voice_packet).

    `voices` = opvoice.OperatorVoices des Raums, `session_tts` = Deltas Session-TTS, `cur` = was
    sie gerade spricht (None = Deltas Start-Stimme), `agent` = Identität des Agenten im Solo-Raum.
    Normal: Deltas Stimme = Wahl, ein Operator mit genau dieser Stimme weicht aus.
    Solo: die EINE Stimme des Calls = Wahl, auch gegen den Wunsch des Agenten; zurück auf
    Standard = wieder die Stimme, die ohne Wahl gälte (Agent bzw. Deltas eigene).
    Gibt die Stimme zurück, die die Session-TTS nun spricht (solo.apply_voice)."""
    from . import solo as solo_mode
    from .opvoice import delta_voice

    old = cur or voices.delta
    set_chosen(short)
    new = delta_voice()
    if new != voices.delta:
        for ident in voices.set_delta(new):
            log.info("[voice-pick] operator %s weicht aus -> %s", ident, voices.voice_for(ident))
    if solo:
        picked = chosen() is not None
        want = solo_mode.call_voice(voices.voice_for(agent) if agent else None, old if picked else None,
                                    voices.delta, pick=voices.delta if picked else None)
    else:
        want = new
    return solo_mode.apply_voice(session_tts, want, old)


# ----- Wahl als Raum-Zustand (Bug 22.10.: Handover verlor Leda) -------------------------
# Das Paket delta.voice ist ein Ereignis: ging es an den alten, gehenden Worker oder kam es vor
# dem Handler des neuen an, sprach der neue Worker Charon. Darum schreibt der Worker die Wahl
# als Attribut an den Menschen (Server-Zustand, überlebt jeden Worker); jeder Worker übernimmt
# sie beim Start und bei jeder Attribut-Änderung (worker._sync_role).
ATTR = "vh.delta_voice"


def attr_value(short: str) -> str:
    """Wert für ATTR: Kurzname der Wahl, Standard explizit als Deltas Standard (nie leer)."""
    return short or default_short()


def pick_from_people(people: Any, is_human: Any) -> str | None:
    """Wahl aus den Attributen der Menschen: gültiger Kurzname oder None (kein/ungültiges Attribut).
    Mehrere Menschen: die laufende Wahl gewinnt, sonst der erste."""
    found: list[str] = []
    for p in people:
        if not is_human(p):
            continue
        v = parse((getattr(p, "attributes", None) or {}).get(ATTR) or None)
        if v:
            found.append(v)
    if not found:
        return None
    cur = chosen() or default_short()
    return cur if cur in found else found[0]


def sync_from_people(people: Any, is_human: Any, voices: Any, session_tts: Any, cur: str | None, *,
                     solo: bool, agent: str | None = None) -> str | None:
    """Wahl aus ATTR übernehmen, falls sie von der Wahl dieses Prozesses abweicht (apply_pick).
    Ohne Attribut: nichts tun, `cur` zurück (Default bleibt)."""
    short = pick_from_people(people, is_human)
    if short is None:
        return cur
    want = None if short == default_short() else short
    if want == chosen():
        return cur
    return apply_pick(short, voices, session_tts, cur, solo=solo, agent=agent)


# ----- Konto (angemeldet) ---------------------------------------------------------------
router = APIRouter()
NO_STORE = {"Cache-Control": "no-store"}


@router.get("/api/voice/experimental")
def api_experimental_voices() -> JSONResponse:
    """Eigene Stimmen (experimentell) für die Auswahl; leer, solange der Server sie nicht kennt.
    price_hint (USD je Stunde Rechenzeit) nur, wenn VOICEHOOK_SELFHOST_TTS_PRICE_HINT gesetzt ist."""
    body: dict = {"voices": selfhost_tts.choices()}
    price = selfhost_tts.price_hint()
    if price is not None:
        body["price_hint"] = price
    return JSONResponse(body, headers=NO_STORE)


def catalog() -> dict:
    """Alle Stimmen für die Stimmen-Ansicht (Inhaber-Entscheidung #22): Gruppen je Anbieter in
    Anzeige-Reihenfolge (Google, Qwen), je Gruppe Preis in US-Cent je Minute
    (voiceprices.py, None = unbekannt) und Stimmen {voice, label, gender, langs, clip}.
    Eigene Stimmen nur, wenn ihr Server eingerichtet ist. default = Standard je Sprache."""
    from . import voiceprices
    from .opvoice import voice_gender

    groups: list[dict] = []
    groups.append({"id": "google", "self_hosted": False, "experimental": False,
                   "price_ct_min": voiceprices.ct_per_min("google"),
                   "voices": [{"voice": v, "label": v, "gender": voice_gender(v) or "m", "langs": ["de", "en"],
                               "clip": True} for v in choices()]})
    if selfhost_tts.qwen_enabled():
        groups.append({"id": "qwen", "self_hosted": True, "experimental": True,
                       "price_ct_min": voiceprices.ct_per_min("qwen"),
                       "voices": [{"voice": selfhost_tts.short_name(v.id), "label": v.label, "gender": v.gender,
                                   "langs": list(v.langs), "clip": False} for v in selfhost_tts.VOICES]})
    default = {"de": google_default_short(), "en": google_default_short()}
    return {"groups": groups, "default": default}


@router.get("/api/voices")
def api_voices() -> JSONResponse:
    """Stimmen-Ansicht der Seite (catalog)."""
    return JSONResponse(catalog(), headers=NO_STORE)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_voice (
    account_id TEXT PRIMARY KEY,
    voice TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""
_INIT_LOCK = threading.Lock()
_INIT_PATHS: set[str] = set()


def _connect():  # noqa: ANN202
    from .billing import db

    conn = db.connect()
    key = str(db.db_path())
    if key not in _INIT_PATHS:
        with _INIT_LOCK:
            if key not in _INIT_PATHS:
                conn.executescript(_SCHEMA)
                _INIT_PATHS.add(key)
    return conn


def load(account_id: str | None) -> str:
    """Gespeicherte Wahl des Kontos ("" = Standard / nichts gespeichert)."""
    if not account_id:
        return ""
    conn = _connect()
    try:
        row = conn.execute("SELECT voice FROM user_voice WHERE account_id = ?", (account_id,)).fetchone()
    finally:
        conn.close()
    v = parse(row["voice"]) if row else ""
    return v or ""


def save(account_id: str, voice: str) -> str:
    """Wahl speichern ("" = Standard: Zeile weg). Gibt die gespeicherte Wahl zurück."""
    conn = _connect()
    try:
        with conn:
            if voice:
                conn.execute(
                    "INSERT INTO user_voice(account_id, voice, updated_at) VALUES (?, ?, ?) "
                    "ON CONFLICT(account_id) DO UPDATE SET voice = excluded.voice, updated_at = excluded.updated_at",
                    (account_id, voice, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
            else:
                conn.execute("DELETE FROM user_voice WHERE account_id = ?", (account_id,))
    finally:
        conn.close()
    return voice


def _account(request: Request) -> str:
    from . import style_routes

    acc = style_routes._require_account(request)
    if not style_routes._rate_ok("voice:" + acc, style_routes.ME_LIMIT, style_routes.ME_WINDOW):
        raise HTTPException(status_code=429, detail="rate_limited")
    return acc


@router.get("/api/me/voice")
def api_my_voice(request: Request) -> JSONResponse:
    """Gemerkte Stimme des angemeldeten Kontos ("" = Standard). Gast: 401."""
    return JSONResponse({"voice": load(_account(request))}, headers=NO_STORE)


@router.put("/api/me/voice")
async def api_put_my_voice(request: Request) -> JSONResponse:
    """{voice: "<Kurzname>"|""} am Konto merken. Ungültig/gesperrt: 422."""
    from . import style_routes

    acc = _account(request)
    data = await style_routes._json_body(request, 512)
    v = parse(data.get("voice")) if isinstance(data, dict) else None
    if v is None:
        raise HTTPException(status_code=422, detail="unknown voice")
    if v == default_short():
        v = ""
    return JSONResponse({"voice": save(acc, v)}, headers=NO_STORE)
