"""Agent ruft an (MCP-Tool `create_call`, Produktentscheidung 09.10.2026, Variante B).

Ein Agent legt einen neuen Raum an und bekommt zwei Links:
  human_url            für seinen Menschen (Browser); wer ihn öffnet, startet den Call und
                       ZAHLT ihn, mit derselben Logik wie /api/host-call (erst Gratis-Euro
                       des Tages, dann Wallet nach Login, sonst 402, IP-Ratenlimit)
  operator_invite_url  für den Agenten selbst (`join`); öffnet nie einen Call, im Browser 403

Bis ein Mensch öffnet, existiert nur eine Zeile hier: kein LiveKit-Raum, kein Delta,
keine Kosten. Ein Agent-Join davor bekommt 409 ("no human in the room yet"). Ungeöffnete
Räume verfallen nach ttl_s() (Env VH_AGENT_CALL_TTL_S, Default 1800 s): danach 410 für
beide Links. Aufräumen geschieht bei jedem Zugriff (prune), wie bei bridge_store.

Einladungen (tokens.mint_agent_call_invite): HMAC über Raum, Ablauf und Rolle ("ac:h" /
"ac:o"), Ablauf = Lease eines Calls, damit ein Reload während des Calls weiter geht.
Der Ablauf der UNGEÖFFNETEN Einladung steht hier (expires_at), nicht im Code.

Ratenlimits für create_call je Stunde (Env, begründete Defaults):
  VH_AGENT_CALL_PER_IP_H      10   eine einzelne IP (lokale Agenten)
  VH_AGENT_CALL_EGRESS_H      60   alle Nutzer eines bekannten Egress-Netzes zusammen
                                   (claude.ai teilt sich 160.79.104.0/21; ungeöffnete
                                   Räume kosten nichts, darum großzügiger als je IP)
  VH_AGENT_CALL_TOTAL_H      300   global
Je MCP-Session gibt es kein Limit: /mcp ist stateless, es gibt keine Client-Identität.

Datenschutz: Links und Einladungen werden nie gespeichert und nie geloggt; Logzeilen nur
mit Raum, Sprache und Grund. Datei: $VOICEHOOK_STATE_DIR/agent_calls.sqlite.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import sqlite3
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Iterable
from pathlib import Path

from fastapi import HTTPException, Request

logger = logging.getLogger("voicehook.agent_call")

DEFAULT_TTL_S = 1800.0
RATE_WINDOW_S = 3600.0
DEFAULTS = {"VH_AGENT_CALL_PER_IP_H": 10, "VH_AGENT_CALL_EGRESS_H": 60, "VH_AGENT_CALL_TOTAL_H": 300}
KEEP_OPENED_S = 2 * 86400.0   # geöffnete Zeilen: Reload-Prüfung, danach weg

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_calls (
  room TEXT PRIMARY KEY,
  lang TEXT NOT NULL DEFAULT 'de',
  created_at REAL NOT NULL,
  expires_at REAL NOT NULL,
  opened_at REAL,
  solo INTEGER,
  creator TEXT
);
CREATE TABLE IF NOT EXISTS plain_seats (
  room TEXT PRIMARY KEY,
  caller_identity TEXT,
  caller_at REAL,
  created_at REAL
);
"""
_LOCK = threading.Lock()
_HITS: dict[str, deque[float]] = {}


def ttl_s() -> float:
    raw = os.environ.get("VH_AGENT_CALL_TTL_S", "").strip()
    try:
        v = float(raw) if raw else DEFAULT_TTL_S
    except ValueError:
        return DEFAULT_TTL_S
    return v if math.isfinite(v) and v > 0 else DEFAULT_TTL_S


def _limit(name: str) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        v = int(raw) if raw else DEFAULTS[name]
    except ValueError:
        return DEFAULTS[name]
    return max(0, v)


def db_path() -> Path:
    return Path(os.environ.get("VOICEHOOK_STATE_DIR", "/opt/voicehook/state")) / "agent_calls.sqlite"


def connect() -> sqlite3.Connection:
    p = db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=5.0, isolation_level=None, check_same_thread=False)
    conn.executescript(_SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_calls)")}
    if "solo" not in cols:  # Datei von vor dem Ein-Agent-Modus (solo.py): Spalte nachrüsten
        conn.execute("ALTER TABLE agent_calls ADD COLUMN solo INTEGER")
    if "creator" not in cols:  # Datei von vor dem Ersteller-Konto (create_call mit Schlüssel)
        conn.execute("ALTER TABLE agent_calls ADD COLUMN creator TEXT")
    # Datei von vor dem Anrufer-Agenten (claim_caller). Je Spalte einzeln und gegen "gibt es schon" gesichert:
    # zwei gleichzeitige erste Verbindungen nach einem Deploy dürfen sich nicht gegenseitig mit
    # "duplicate column" abbrechen, und nach einem Abbruch zwischen beiden fehlt sonst die zweite für immer.
    for col, typ in (("caller_identity", "TEXT"), ("caller_at", "REAL")):
        if col not in cols:
            try:
                conn.execute(f"ALTER TABLE agent_calls ADD COLUMN {col} {typ}")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e).lower():
                    raise
    with contextlib.suppress(OSError):
        p.chmod(0o600)
    return conn


def prune(conn: sqlite3.Connection, now: float) -> None:
    """Janitor: ungeöffnete nach Ablauf + 1 h (bis dahin 410 mit Grund), geöffnete nach
    KEEP_OPENED_S; danach antwortet die Einladung ohne Zeile ebenfalls 410."""
    conn.execute("DELETE FROM agent_calls WHERE (opened_at IS NULL AND expires_at < ?) "
                 "OR (opened_at IS NOT NULL AND opened_at < ?)", (now - 3600, now - KEEP_OPENED_S))


# ----- create_call ---------------------------------------------------------------------

def rate_error(ip: str, *, trusted: bool, now: float | None = None) -> str | None:
    """Gleitendes Stundenfenster: global, Egress-Netz (alle zusammen) bzw. einzelne IP.
    Zählt nur, wenn alle Töpfe frei sind."""
    now = time.monotonic() if now is None else now
    keys = [("total", _limit("VH_AGENT_CALL_TOTAL_H"), "too many new calls, try again later"),
            ("egress", _limit("VH_AGENT_CALL_EGRESS_H"), "too many new calls from this network, try again later")
            if trusted else
            (f"ip:{ip}", _limit("VH_AGENT_CALL_PER_IP_H"), "too many new calls from this address, try again later")]
    with _LOCK:
        for key, limit, msg in keys:
            dq = _HITS.setdefault(key, deque())
            while dq and now - dq[0] > RATE_WINDOW_S:
                dq.popleft()
            if len(dq) >= limit:
                return msg
        for k in keys:
            _HITS[k[0]].append(now)
        if len(_HITS) > 5000:
            for k in [k for k, v in _HITS.items() if not v]:
                _HITS.pop(k, None)
    return None


def create(room: str, lang: str, *, now: float | None = None, solo: bool | None = None,
           creator: str | None = None) -> float:
    """Zeile für einen neuen, ungeöffneten Raum; gibt expires_at (Wanduhr) zurück.
    `solo` (solo.py): None = Default des Servers, sonst ausdrücklich an/aus.
    `creator`: Konto des create_call-Aufrufers (Agenten-Schlüssel), None = anonym; wird beim
    ersten Öffnen Ersteller des Raums (room_creator), unabhängig vom Browser des Öffnenden."""
    now = time.time() if now is None else now
    exp = now + ttl_s()
    conn = connect()
    try:
        prune(conn, now)
        conn.execute("INSERT INTO agent_calls (room, lang, created_at, expires_at, solo, creator) "
                     "VALUES (?,?,?,?,?,?)", (room, lang, now, exp, None if solo is None else int(bool(solo)),
                                              creator or None))
    finally:
        conn.close()
    logger.info("[agent-call] created room=%s lang=%s ttl_s=%d", room, lang, int(exp - now))
    return exp


def _row(conn: sqlite3.Connection, room: str) -> tuple | None:
    return conn.execute("SELECT lang, expires_at, opened_at FROM agent_calls WHERE room = ?",
                        (room,)).fetchone()


_EXPIRED = "call link expired: nobody opened it in time, create a new call"


def room_lang(room: str) -> str | None:
    """Sprache des Agent-Calls (create_call lang), sonst None."""
    try:
        conn = connect()
        try:
            row = _row(conn, room)
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return row[0] if row and row[0] in ("de", "en") else None


def is_agent_call(room: str) -> bool:
    try:
        conn = connect()
        try:
            return _row(conn, room) is not None
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def solo_flag(room: str) -> bool | None:
    """Ein-Agent-Flag aus create_call (True/False) oder None (kein Agent-Call, nicht gesetzt)."""
    try:
        conn = connect()
        try:
            row = conn.execute("SELECT solo FROM agent_calls WHERE room = ?", (room,)).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return None if row is None or row[0] is None else bool(row[0])


# ----- Mensch öffnet (GET/POST /api/token mit Einladung "ac:h") --------------------------

def before_human_join(room: str, role: str, request: Request | None, *,
                      now: float | None = None) -> str | None:
    """Vor dem Token für den Menschen. Erstes Öffnen: Zahler aus DIESER Anfrage bestimmen
    (billing_routes.payer_for_call, wie host-call) und den Raum an ihn binden; danach ist
    er ein normaler bezahlter Raum (_adopt_operator_room greift nicht). Reload: nichts.
    Gibt die Call-Sprache zurück (für _set_room_lang vor dem CreateRoom)."""
    if role != "h":
        raise HTTPException(status_code=403, detail=(
            "invalid invite: this is the agent invite, open the room link in the browser"))
    from . import billing_routes, freetier, kundenlernen  # noqa: PLC0415
    from . import server as srv  # noqa: PLC0415
    from .billing import db  # noqa: PLC0415

    now = time.time() if now is None else now
    with _LOCK:
        conn = connect()
        try:
            prune(conn, now)
            row = _row(conn, room)
            if row is None:
                raise HTTPException(status_code=410, detail=_EXPIRED)
            lang, exp, opened = row
            if opened is not None:
                return lang
            if now > exp:
                raise HTTPException(status_code=410, detail=_EXPIRED)
            if request is None:  # kein Zahler bestimmbar: nie gratis öffnen
                raise HTTPException(status_code=402, detail="payment context missing")
            ip = billing_routes.client_ip(request)
            # Ersteller wie bisher = angemeldeter Browser des Öffnenden. NUR wenn der Öffnende
            # kein Konto hat: Konto des create_call-Aufrufers (Agenten-Schlüssel), falls bekannt
            # (Prod 12.11. prime-orbit-vivid-EAJA: Öffnen ohne Login -> kein room_creator ->
            # eigener Agenten-Schlüssel abgelehnt).
            browser = billing_routes.request_account(request)
            creator = None if browser else conn.execute(
                "SELECT creator FROM agent_calls WHERE room = ?", (room,)).fetchone()[0]
            # Ersteller von der Abrechnung ausgenommen (VH_FREE_EXEMPT_ACCOUNTS, Inhaber) und Öffnen ohne Login
            # (Live 09.12. solid-prime-ivory-6BB8: Inhabers Call endete nach 642 s mit free_limit, weil sein Browser
            # nicht angemeldet war): Raum ungezählt. NUR die Ausnahme geht über, nie Guthaben oder Gratis des
            # Erstellers (Auflage #1046 B1: ein fremder Öffner kostet den Ersteller nie etwas).
            exempt_creator = bool(creator) and freetier.account_exempt(creator)
            if exempt_creator:
                wallet, free_keys = None, freetier.identity_keys(
                    request.headers.get(freetier.ANON_HEADER), ip, account=None)
            else:
                wallet, free_keys = billing_routes.payer_for_call(request, "normal", ip)  # 402
            if not srv._host_rate_ok(ip):
                raise HTTPException(status_code=429, detail="rate limited, try again later")
            if creator:
                db.set_room_creator(room, creator)
            if exempt_creator:   # account = Ersteller: Worker erkennt den Raum (Deckel, Ledger "exempt_creator")
                freetier.register_room(room, "normal", free_keys, exempt=True, account=creator)
            else:
                billing_routes.register_new_room(room, "normal", wallet, free_keys, srv.CALL_LEASE_S,
                                                account=browser)
            kundenlernen.call_started_pending(room, browser, "normal", wallet, free_keys, "mcp")
            conn.execute("UPDATE agent_calls SET opened_at = ? WHERE room = ?", (now, room))
        finally:
            conn.close()
    whose = "browser" if browser else ("call" if creator else "none")
    logger.info("[agent-call] opened room=%s payer=%s creator=%s", room,
                "exempt_creator" if exempt_creator else ("wallet" if wallet else ("free" if free_keys else "none")),
                whose)
    with contextlib.suppress(Exception):   # Trichter: nur die Klasse am Raum, ein Zähler darf nie einen Call stören
        from . import funnel_store  # noqa: PLC0415

        funnel_store.mark(room, f"creator_{whose}")
    return lang


# Produktentscheidung 10.10. (UQYE): das eingebaute Browser-Pane der Claude-Desktop-App blockiert das
# Mikrofon; der Mensch muss den Link im normalen Browser öffnen. Der Agent gibt share_text
# wörtlich weiter. Enthält den Link: nie loggen. Genau EIN Link (Produktentscheidung 16.10.): der Werbelink
# (UTM e15, Quelle create-call) ist raus, wer im Call-Kontext ist, klickte den falschen.
_SHARE_TEXT = {
    "de": ("Hier ist der Link zu unserem Call: {url} Öffne ihn bitte in deinem normalen Browser "
           "(z. B. Rechtsklick, dann in Chrome oder Safari öffnen), nicht im internen Browser der "
           "App, sonst geht das Mikrofon nicht."),
    "en": ("Here is the link to our call: {url} Please open it in your normal browser (for example "
           "right click, then open in Chrome or Safari), not in the app's built-in browser, "
           "otherwise the microphone won't work."),
}
# Reihenfolge (Produktentscheidung 10.10., 89WL): der Link stand nur als Zwischentext da, manche Clients zeigen
# nur die finale Nachricht (Remote, Handy). share_text ist IMMER die letzte Zeile der Chat-Nachricht.
# Produktentscheidung 19.10. (Live-Call, nach #446): (1) während eines blockierenden join sah der Nutzer den
# Link davor nicht (Claude Code zeigt ihn erst am Turn-Ende), (2) nach ca. 2 min endete der Turn,
# der Nutzer öffnete später, niemand kam: Agenten handeln nur in einem Turn. Neu: VOR dem Link einen
# Hintergrund-Watcher starten (REFERENCE.md, Bridge-join bis Session/410), Turn mit dem Link als
# letzter Zeile beenden; das Ende des Watchers weckt den Agenten. Ohne Hintergrund-Befehle: join,
# wenn der Nutzer "offen" sagt. Der Raum startet weiter erst mit einem Menschen.
# 21.10. (Inhaber B): ohne Hintergrund-Befehle schlief der Agent nach dem Turn-Ende ein. Neu:
# share_text als Text ZUERST, dann join wiederholen bis session, Turn nie vorher beenden.
# Produktentscheidung 16.10. ("ihr macht das immer falsch"): ein Subagent erzeugte den Call, der Link blieb im
# Subthread. Die Verhaltensregeln stehen seit 17.10. im MCP-Skill und im join-Kontext (context._MAIN_ONLY);
# CREATE_INSTRUCTIONS/MAIN_AGENT_ONLY waren seitdem toter Code, 19.10. entfernt.
WAITING_SHARE = ("Show this share_text, verbatim, to your user as text before the next join, and end "
                 "every message to them with it until they are in the call. Keep joining until it "
                 "returns session (or let a background command that wakes you do it); do not end "
                 "your turn before that.")


def share_text(human_url: str, lang: str) -> str:
    return _SHARE_TEXT["en" if lang == "en" else "de"].format(url=human_url)




def link(room: str, lang: str, role: str) -> str:
    """Einladungslink zum Agent-Call (role "h" Mensch mit &go=1, "o" Agent). Frisch gemintet,
    auch für waiting_for_human (jede gültige ac:h-Einladung dieses Raums öffnet ihn). Nie loggen."""
    from . import server as srv  # noqa: PLC0415
    from .tokens import mint_agent_call_invite  # noqa: PLC0415

    inv_exp = int(time.time() + srv.CALL_LEASE_S)  # Reload während des Calls; Verfall ungeöffnet: Zeile
    base = os.environ.get("VOICEHOOK_PUBLIC_URL", "https://voicehook.ai").rstrip("/")
    lang_q = "&lang=en" if lang == "en" else ""
    url = f"{base}/r/{room}?invite={mint_agent_call_invite(room, inv_exp, role)}{lang_q}"
    # human_url mit &go=1 (wie der Review-Link): "Tap to join" für genau diesen Raum; ohne
    # go=1 legte der Mensch per "Add your AI" einen NEUEN Raum an (Review-Fund 09.10.).
    return url + "&go=1" if role == "h" else url


def waiting(room: str, reason: str, left: float | None) -> dict:
    """join-Antwort, solange der Mensch nicht da ist: Erfolg, kein Fehler (REST 200, MCP ohne
    isError), mit share_text erneut (der Agent beendet jede Nachricht damit)."""
    conn = connect()
    try:
        row = _row(conn, room)
    finally:
        conn.close()
    lang = row[0] if row else "de"
    from . import humans  # noqa: PLC0415

    msg = WAITING_MSG if reason == "not_opened" else LEFT_MSG.format(grace=int(humans.no_human_seconds()))
    out = {"status": "waiting_for_human", "retry": True, "reason": reason, "next_action": NEXT_ACTION,
           "message": f"{msg} {WAITING_SHARE}", "share_text": share_text(link(room, lang, "h"), lang)}
    if left is not None:
        out["expires_in"] = int(left)
    return out


# ----- Agent tritt bei (Operator-Join mit Einladung "ac:o" oder "ac:h") ------------------

NOT_OPENED_MSG = ("no human in the room yet: the person has not opened human_url yet. Call join "
                  "again now (the link expires in {left} s)")
WAITING_MSG = "The person has not opened the link yet. Call join again now."
# Feld next_action in waiting_for_human (21.10., Inhaber B): der Agent beendete nach 50 s den Turn
# und schlief ein. Steht in der Antwort, nicht in der Tool-Beschreibung.
NEXT_ACTION = ("Call join again right now with the same invite_url and keep repeating it until it "
               "returns `session`; do not end your turn before. Then keep calling next in a loop.")
RESTART_MSG = ("server restarting: call join again in 2 s, the call stays valid")
LEFT_MSG = ("the person left the call: call join again now to wait for them to come back "
            "(the call stays open about {grace} s), or stop if they do not return")


def _state(room: str, now: float) -> tuple[str, float]:
    """("open" | "not_opened", Sekunden bis Verfall) oder HTTPException 410."""
    conn = connect()
    try:
        row = _row(conn, room)
    finally:
        conn.close()
    if row is None:
        raise HTTPException(status_code=410, detail=_EXPIRED)
    _lang, exp, opened = row
    if opened is None:
        if now > exp:
            raise HTTPException(status_code=410, detail=_EXPIRED)
        return "not_opened", exp - now
    return "open", 0.0


# So lange gilt ein frisch vergebener Platz als besetzt, auch wenn sein Halter noch nicht in der
# Teilnehmerliste steht: zwischen Vergabe und LiveKit-Verbindung des Halters liegt der Verbindungsaufbau.
# Ohne die Frist nähme ein zweiter Join in dieser Lücke den Platz weg.
CALLER_GRACE_S = 30.0


def claim_caller(room: str, identity: str, *, present: Iterable[str] | None,
                 replaced: Iterable[str] = (), now: float | None = None, konto: bool = False,
                 rejoin: bool = False) -> bool:
    """Anrufer-Platz des Raums für `identity` belegen (deltaroute.CALLER_ATTR). Genau ein Platz je Raum.

    Vergeben wird nur für einen geöffneten Call ohne Konto des create_call-Aufrufers. Frei ist der Platz,
    wenn ihn niemand hält, wenn der Halter in `replaced` steht (der Server hat dessen Sitzung in diesem Join
    selbst beendet) oder wenn der Halter nicht in `present` steht (echte LiveKit-Teilnehmerliste) und seine
    Vergabe älter als CALLER_GRACE_S ist. `present` None = Liste nicht lesbar: ein gehaltener Platz bleibt
    gehalten (im Zweifel kein Wecken). Belegt wird mit EINEM bedingten UPDATE auf den gelesenen Halter: von
    zwei gleichzeitigen Joins bekommt genau einer den Platz.

    `rejoin` (CLI-Neustart mit einer selbst mitgebrachten Identität, Karte XXXXXXXX): Platz nur, wenn
    `identity` genau die gespeicherte caller_identity ist UND laut lesbarer Liste gerade nicht anwesend.
    Jede andere mitgebrachte Identität: nie, auch wenn der Platz frei ist. Ob eine gültige Einladung
    vorliegt, prüft der Aufrufer vorher; die Identität allein reicht nie."""
    now = time.time() if now is None else now
    if not room or not identity:
        return False
    conn = connect()
    try:
        row = conn.execute("SELECT creator, expires_at, opened_at, caller_identity, caller_at "
                           "FROM agent_calls WHERE room = ?", (room,)).fetchone()
        if row is None or row[0] or row[2] is None:
            return False   # kein agent_call, Call mit Konto, oder noch nicht geöffnet
        holder, at = row[3], float(row[4] or 0.0)
        if rejoin and (holder != identity or present is None or identity in set(present)):
            return False
        held = bool(holder) and holder != identity and holder not in set(replaced)
        if held and (present is None or holder in set(present) or now - at <= CALLER_GRACE_S):
            return False
        cur = conn.execute("UPDATE agent_calls SET caller_identity = ?, caller_at = ? WHERE room = ? "
                           "AND caller_identity IS ?", (identity, now, room, holder))
        ok = cur.rowcount == 1
    finally:
        conn.close()
    if ok:   # nur ob vergeben und an wen (gekürzt), nie Inhalte
        logger.info("[agent-call] anrufer-platz room=%s an=%s vorher=%s konto=%s", room, identity[:12],
                    (holder or "-")[:12], "ja" if konto else "nein")
    return ok


def allow_plain(room: str, *, now: float | None = None) -> None:
    """Diesen Raum für claim_plain freigeben: er wurde gerade auf der Seite OHNE Konto gestartet (host-call,
    live-room). Nur der Server ruft das beim Anlegen des Raums. Ohne diese Zeile gibt es nie einen Platz:
    Operator-Räume (per HMAC-Einladung übernommen, Inhabers interne Calls) bleiben außen vor (Auflage
    #1115), ebenso jeder Raum, den der Server nicht selbst auf diesem Weg angelegt hat. Ein Fehler hier darf
    den Call nie stören: der Aufrufer unterdrückt Ausnahmen, der Agent ist dann wie bisher Gast."""
    now = time.time() if now is None else now
    if not room:
        return
    conn = connect()
    try:
        conn.execute("INSERT OR IGNORE INTO plain_seats (room, created_at) VALUES (?, ?)", (room, now))
        conn.execute("DELETE FROM plain_seats WHERE created_at < ?", (now - KEEP_OPENED_S,))
    finally:
        conn.close()


def claim_plain(room: str, identity: str, *, present: Iterable[str] | None, replaced: Iterable[str] = (),
                now: float | None = None, rejoin: bool = False) -> bool:
    """Anrufer-Platz für einen Raum, den NICHT create_call angelegt hat (Karte XXXXXXXX): der Besucher
    startet den Call auf der Startseite ohne Konto, kopiert den Link, sein Agent tritt damit bei. Dieselben
    Regeln wie claim_caller (ein Platz je Raum, frei wenn niemand ihn hält, der Halter ersetzt wurde oder
    nach CALLER_GRACE_S nicht in der lesbaren Teilnehmerliste steht; rejoin nur für den gespeicherten,
    abwesenden Halter; ein bedingtes UPDATE). Eigene Tabelle plain_seats, weil diese Räume keine Zeile in
    agent_calls haben und eine dort andere Prüfungen auslösen würde (409 "nicht geöffnet", Verfall).
    Nur für Räume, die allow_plain freigegeben hat (auf der Seite ohne Konto gestartet); sonst nie.
    Ob der Raum ein Konto hat und die Einladung gilt, prüft der Aufrufer; für create_call-Räume: nie."""
    now = time.time() if now is None else now
    if not room or not identity:
        return False
    conn = connect()
    try:
        if conn.execute("SELECT 1 FROM agent_calls WHERE room = ?", (room,)).fetchone() is not None:
            return False
        row = conn.execute("SELECT caller_identity, caller_at FROM plain_seats WHERE room = ?", (room,)).fetchone()
        if row is None:
            return False   # nicht auf der Seite ohne Konto gestartet (z. B. Operator-Raum)
        holder, at = row[0], float(row[1] or 0.0)
        if rejoin and (holder != identity or present is None or identity in set(present)):
            return False
        held = bool(holder) and holder != identity and holder not in set(replaced)
        if held and (present is None or holder in set(present) or now - at <= CALLER_GRACE_S):
            return False
        cur = conn.execute("UPDATE plain_seats SET caller_identity = ?, caller_at = ? WHERE room = ? "
                           "AND caller_identity IS ?", (identity, now, room, holder))
        ok = cur.rowcount == 1
    finally:
        conn.close()
    if ok:   # nur ob vergeben und an wen (gekürzt), nie Inhalte
        logger.info("[agent-call] anrufer-platz startseite room=%s an=%s vorher=%s", room, identity[:12],
                    (holder or "-")[:12])
    return ok


def creator_state(room: str, *, now: float | None = None) -> tuple[str, str] | None:
    """(Ersteller-Konto, "not_opened" | "open") eines create_call-Raums, der noch gilt; sonst
    None (unbekannt, ungeöffnet verfallen oder ohne Ersteller-Konto). Für notify_me vor dem
    Beitritt (Produktentscheidung 07.12.): nur der angemeldete Ersteller darf sich selbst erreichen."""
    now = time.time() if now is None else now
    if not isinstance(room, str) or not room:
        return None
    conn = connect()
    try:
        row = conn.execute("SELECT creator, expires_at, opened_at FROM agent_calls WHERE room = ?",
                           (room,)).fetchone()
    finally:
        conn.close()
    if row is None or not row[0]:
        return None
    if row[2] is None:
        return (row[0], "not_opened") if now <= float(row[1]) else None
    return row[0], "open"


def before_operator_join(room: str, *, now: float | None = None) -> None:
    """410, wenn der Link ungeöffnet verfallen ist; 409, solange kein Mensch geöffnet hat
    (ohne LiveKit-Abfrage, es gibt noch keinen Raum)."""
    st, left = _state(room, time.time() if now is None else now)
    if st == "not_opened":
        raise HTTPException(status_code=409, detail=NOT_OPENED_MSG.format(left=int(left)))


# Agent-Join wartet als Long-Poll (wie `next`, Progress alle 10 s im MCP-Tool), bis der
# Mensch geöffnet hat UND im Raum ist. JOIN_WAIT_S gilt für REST und unbekannte MCP-Clients:
# Cursor und ChatGPT brechen Tool-Aufrufe nach ~60 s ab, Progress verlängert dort nicht.
JOIN_WAIT_S = 50.0
# Claude-Clients (claude.ai/Desktop-Connector über 160.79.104.0/21, Claude Code per User-Agent
# oder clientInfo) warten länger (21.10., Agenten schliefen nach 50 s waiting_for_human ein):
# claude.ai/Desktop brechen Remote-Tool-Aufrufe nach 240 s Wanduhr ab (Progress zählt nicht),
# Claude Code nach 5 min ohne Progress. Default 200 s mit Abstand, Env VH_MCP_JOIN_WAIT_CLAUDE_S,
# gedeckelt auf JOIN_WAIT_CLAUDE_MAX_S.
JOIN_WAIT_CLAUDE_S = 200.0
JOIN_WAIT_CLAUDE_MAX_S = 230.0


def join_wait_claude_s() -> float:
    raw = os.environ.get("VH_MCP_JOIN_WAIT_CLAUDE_S", "").strip()
    try:
        v = float(raw) if raw else JOIN_WAIT_CLAUDE_S
    except ValueError:
        v = JOIN_WAIT_CLAUDE_S
    if not math.isfinite(v) or v <= 0:
        v = JOIN_WAIT_CLAUDE_S
    return min(v, JOIN_WAIT_CLAUDE_MAX_S)


JOIN_POLL_S = 1.0
JOIN_PROGRESS_S = 10.0
DRAIN_POLL_S = 0.25   # Neustart (DRAINING) spätestens so schnell bemerken (__main__.DRAIN_GRACE_S 2 s)


async def wait_ready(room: str, timeout: float | None = None, *,
                     tick: Callable[[float, float], Awaitable[None]] | None = None,
                     tick_every: float | None = None) -> dict | None:
    """Agent-Join auf einen Agent-Call: bis `timeout` s warten, bis der Mensch human_url
    geöffnet hat und gerade im Raum ist (auch nach einem Weggang innerhalb der Schonfrist:
    gleicher Link = Rückkehr). Danach 409 mit Anweisung ("call join again now") bzw. 410.
    So entscheidet kein Modell über ein vorzeitiges leave, und es entsteht nie ein Raum
    ohne Menschen."""
    from . import bridge  # noqa: PLC0415
    from . import server as srv  # noqa: PLC0415

    timeout = JOIN_WAIT_S if timeout is None else timeout
    tick_every = JOIN_PROGRESS_S if tick_every is None else tick_every
    start = time.monotonic()
    next_tick = tick_every
    while True:
        if bridge.DRAINING:
            # Neustart (Deploy): sauber mit 503 antworten, bevor uvicorn die Verbindung
            # schließt (13:33 UTC 10.10.: abgeschnittener Long-Poll = kein JSON beim Agenten).
            # Zustand liegt in agent_calls.sqlite, der neue Prozess macht weiter.
            raise HTTPException(status_code=503, detail=RESTART_MSG)
        st, left = await asyncio.to_thread(_state, room, time.time())  # 410 geht durch
        if st == "open" and await asyncio.to_thread(srv._room_has_human, room):
            return
        elapsed = time.monotonic() - start
        if elapsed >= timeout:
            # Kein Fehler (Produktentscheidung 10.10., 89WL): der Mensch ist (noch) nicht da. join antwortet
            # mit Erfolg und waiting_for_human, der Agent ruft join sofort erneut (REST 200, MCP
            # ohne isError). 409/410 bleiben für echte Fehler (abgelaufen, falscher Link).
            if st == "not_opened":
                return await asyncio.to_thread(waiting, room, "not_opened", left)
            return await asyncio.to_thread(waiting, room, "left", None)
        if tick is not None and elapsed >= next_tick:
            next_tick += tick_every
            with contextlib.suppress(Exception):  # Keepalive darf join nie abbrechen
                await tick(elapsed, timeout)
        pause, slept = min(JOIN_POLL_S, max(0.0, timeout - elapsed)), 0.0
        while slept < pause and not bridge.DRAINING:  # LiveKit nur je JOIN_POLL_S fragen
            step = min(DRAIN_POLL_S, pause - slept)
            await asyncio.sleep(step)
            slept += step
