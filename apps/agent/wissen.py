"""Wissen je Inhaber, das Delta selbst durchsucht (v6 Schritt 1, Produktentscheidung 09.12.2026: "ich will die ehrliche
graphsuche für delta testen nicht dein say befehl").

- Speicher: EIGENE Datei wissen.sqlite im State-Verzeichnis (Tabelle `wissen_knoten` je Konto, Volltextsuche
  FTS5 `wissen_fts`, bm25). Nicht kanban.sqlite: dessen unbefristete Kopien (Karte XXXXXXXX) würden Wissen und
  gelöschte Einträge mitnehmen (Auflage 3, Entscheidung Team 09.12.). Ohne FTS5: Wortsuche in Python.
- Schreiben nur über `importieren()` (Route POST /api/wissen/import, Agenten-Schlüssel des Kontos). Die
  Quelle (Schlüssel-Kennung, Label) setzt der Server aus dem Schlüssel, nie aus dem Inhalt (Auflage 1).
- Secret-Filter vor dem Schreiben: Treffer werden mit Grund abgelehnt und NICHT gespeichert (Auflage 3);
  jede Ablehnung steht in der Antwort (keine stillen Caps).
- Löschen: Zeile wirklich weg (secure_delete, FTS optimize, wal_checkpoint TRUNCATE), je Eintrag, je Quelle
  seit Zeitpunkt oder alles. Konto-Löschung räumt mit (kanban_store.delete_account -> delete_account).
- Gleiche Kennung aus einer fremden Quelle überschreibt nie (Ablehnung mit Grund).
- Treffer tragen eine Güte: "gut", wenn das seltenste Wort der Frage (kleinste Dokumentfrequenz im Konto)
  und mindestens die Hälfte der Fragewörter im Treffer stehen, sonst "schwach" (Messung PR #1142).
- `WissenRead.search()`: Werkzeug `wissen_search` für Delta (delta_tools.py). Gast im Raum: Ablehnung
  (dieselbe Prüfung wie kanban_read). Logs nur Anzahlen und ms, nie Suchtext oder Inhalte.
Reine Logik ohne livekit-Import.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field

logger = logging.getLogger("voicehook.wissen")

FLAG = "VOICEHOOK_DELTA_WISSEN"
KENNUNG_MAX = 80
TYP_MAX = 40
THEMA_MAX = 120
TEXT_MAX = 2000
HERKUNFT_MAX = 160
IMPORT_MAX = 2000      # Einträge je Anfrage (Größe der Anfrage, keine Drossel: mehr in Portionen schicken)
LIMIT = 3              # Treffer je Suche
READ_MAX = 1500        # Länge einer Werkzeug-Antwort
HIT_MAX = 420          # Text je Treffer in der Antwort

GUEST_LINE = ("Dein Wissen bespreche ich nur, wenn du allein mit deinen Agenten bist.",
              "I only discuss your knowledge when you are alone with your agents.")
NO_ACCOUNT = ("Kein Konto verbunden.", "No account connected.")
# Ansage vor der Suche, vom Code gesprochen (Review A2: vom Modell formuliert warf der Ausgabefilter
# "let me look that up" weg). Mit Grund (Produktentscheidung 09.12.), ohne Wartesatz-/Handgriff-Muster (Test).
ANNOUNCE = ("Ich schlag das kurz in deinem Wissen nach, damit ich nichts Falsches sage.",
            "I'm checking your knowledge base first, so I don't guess.")
NOTHING = ("In deinem Wissen steht dazu nichts. Sag das ehrlich und erfinde nichts.",
           "Nothing about this is in your knowledge. Say so honestly and invent nothing.")

# Secret-Filter. Muster wie activity._SECRET, an Agenten-Notizen angepasst und am Brain-Export 09.12. gemessen
# (987 Einträge, Zahlen im PR #1142):
# - "32 Zeichen am Stück" traf dort 285 Dateipfade: langer Lauf zählt nur ohne "/" und mit Ziffern UND Buchstaben;
# - "bearer <irgendwas>" traf Platzhalter wie "Bearer $TOKEN": nur mit echtem Wert (ab 16 Zeichen);
# - Schlüsselwort mit Präfix (api_key=, LEMLIST_API_KEY:, access_token=, client_secret=), deutsch (Passwort,
#   Kennwort) und "ist/is" als Trenner; Zugangsdaten in URLs (user:pass@); PEM-Private-Keys (Review).
_VH_KEY = re.compile(r"\bvh(?:ak|dv|w)_[A-Za-z0-9_-]{8,}")
_SECRET = re.compile(
    r"\b(?:sk|rk|pk)[_-](?:live|test|ant)?[_-]?[A-Za-z0-9_-]{8,}"
    r"|\b(?:re|whsec|ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{8,}"
    r"|\bxox[abpr]-[A-Za-z0-9-]{8,}|\bAKIA[0-9A-Z]{16}\b|\bAIza[0-9A-Za-z_-]{20,}"
    r"|\beyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+)*"
    r"|\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"
    # Schlüsselwort ohne \b und ohne Präfix-Klasse: findet api_key=, LEMLIST_API_KEY:, client_secret= genauso
    # (search sucht überall), ohne dass die Regex jede Startposition eines langen Worts neu probiert
    # (vorher "[A-Za-z0-9_-]*(?:token|…)": Import 10 000 Einträge 5,7 s von 7,4 s im Secret-Filter)
    r"|(?:token|key|secret|passw(?:or)?d|passwort|kennwort|pwd)"
    r"\s*(?:[=:]|\s(?:ist|is)\s)\s*[^\s$<{]\S*"
    r"|://[^\s/:@]+:[^\s/@]+@"   # user:pass@ in URLs (Schema davor egal; [a-z][a-z0-9+.-]* kostete je Wort)
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----",
    re.IGNORECASE,
)
_LONG = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+=_-]{32,}(?![A-Za-z0-9+/=_-])")


def _long_secret(s: str) -> bool:
    return any(re.search(r"\d", m) and re.search(r"[A-Za-z]", m) for m in _LONG.findall(s))


_TOK = re.compile(r"[\wäöüß]+", re.IGNORECASE)
_STOP = frozenset((  # noqa: SIM905 (lesbar als Text)
    "der die das den dem des ein eine einer eines einem einen und oder aber ist sind war waren wird werden "
    "hat haben hatte ich du er sie es wir ihr mir mich dir dich uns euch mal noch schon wann wie was wer wo "
    "warum wieso welche welcher welches mit von zu zum zur im in am an auf aus bei für nach über unter vor "
    "nicht kein keine auch nur so da dann denn doch ja nein bitte kannst kann können soll sollen muss "
    "the a an and or but is are was were be been have has had i you he she it we they me my your our "
    "what when where who why how which with from to of in on at for by not no yes please can could"
).split())

_SCHEMA = """
CREATE TABLE IF NOT EXISTS wissen_knoten (
  id INTEGER PRIMARY KEY,
  account TEXT NOT NULL,
  kennung TEXT NOT NULL,
  typ TEXT NOT NULL DEFAULT '',
  thema TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL,
  herkunft TEXT NOT NULL DEFAULT '',
  quelle_key TEXT NOT NULL,
  quelle_label TEXT NOT NULL DEFAULT '',
  created REAL NOT NULL,
  last_touched REAL NOT NULL,
  UNIQUE(account, kennung)
);
CREATE INDEX IF NOT EXISTS wissen_knoten_quelle ON wissen_knoten(account, quelle_key, created);
CREATE TABLE IF NOT EXISTS wissen_luecken (
  id INTEGER PRIMARY KEY,
  account TEXT NOT NULL,
  frage TEXT NOT NULL,
  schluessel TEXT NOT NULL,
  anzahl INTEGER NOT NULL DEFAULT 1,
  created REAL NOT NULL,
  zuletzt REAL NOT NULL,
  UNIQUE(account, schluessel)
);
CREATE INDEX IF NOT EXISTS wissen_luecken_zuletzt ON wissen_luecken(zuletzt);
"""
_FTS = ("CREATE VIRTUAL TABLE IF NOT EXISTS wissen_fts USING fts5(thema, text, "
        "tokenize='unicode61 remove_diacritics 2')")


class WissenError(Exception):
    def __init__(self, code: int, error: str, detail: str = "") -> None:
        super().__init__(error)
        self.code, self.error, self.detail = code, error, detail


def enabled() -> bool:
    """Standard an; VOICEHOOK_DELTA_WISSEN=0 schaltet Werkzeug und Kontextzeile aus."""
    return os.environ.get(FLAG, "").strip().lower() not in ("0", "false", "off", "aus")


_FTS_OK: list[bool] = []   # FTS5 im SQLite dieses Prozesses vorhanden? (einmal geprüft)


def db_path() -> Path:
    return Path(os.environ.get("VOICEHOOK_STATE_DIR", "/opt/voicehook/state")) / "wissen.sqlite"


def _connect() -> sqlite3.Connection:
    """wissen.sqlite (eigene Datei, chmod 600, WAL); Tabellen IF NOT EXISTS je Verbindung, damit eine neue
    Datei sofort vollständig ist."""
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None, check_same_thread=False)
    with contextlib.suppress(OSError):
        path.chmod(0o600)
    with contextlib.suppress(sqlite3.DatabaseError):
        conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA secure_delete = ON")
    conn.executescript(_SCHEMA)
    if not _FTS_OK or _FTS_OK[0]:
        try:
            conn.execute(_FTS)
            ok = True
        except sqlite3.OperationalError:
            ok = False
            logger.warning("[wissen] FTS5 fehlt, Wortsuche in Python")
        if not _FTS_OK:
            _FTS_OK.append(ok)
    return conn


def _fts(_conn: sqlite3.Connection) -> bool:
    return bool(_FTS_OK and _FTS_OK[0])


def _reset_for_tests() -> None:
    _FTS_OK.clear()


@contextlib.contextmanager
def _tx():
    conn = _connect()
    try:
        fts = _fts(conn)
        conn.execute("BEGIN IMMEDIATE")
        yield conn, fts
        conn.execute("COMMIT")
    except BaseException:
        with contextlib.suppress(sqlite3.Error):
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


def secret_grund(*texte: object) -> str | None:
    """Grund, wenn ein Text nach Schlüssel/Token aussieht, sonst None."""
    for t in texte:
        s = str(t or "")
        if _VH_KEY.search(s):
            return "voicehook-Schlüssel im Text"
        if _SECRET.search(s):
            return "sieht nach Schlüssel oder Token aus"
        if _long_secret(s):
            return "langer Zufallswert (Ziffern und Buchstaben, 32+ Zeichen)"
    return None


FIELD_MAX = {"kennung": KENNUNG_MAX, "typ": TYP_MAX, "thema": THEMA_MAX, "text": TEXT_MAX,
             "herkunft": HERKUNFT_MAX}


def _norm(v: object) -> str:
    """Leerraum zusammenfassen, nicht kürzen (Länge prüft importieren, Zuviel wird abgelehnt)."""
    return " ".join(str(v or "").split())


def _clean(v: object, cap: int) -> str:
    return " ".join(str(v or "").split())[:cap]


def importieren(account: str, items: object, *, quelle_key: str, quelle_label: str,
                now: float | None = None) -> dict:
    """Einträge eines Agenten des Kontos speichern (neu oder aktualisiert, Schlüssel kennung je Konto).
    -> {"neu", "aktualisiert", "abgelehnt": [{"kennung", "grund"}]}. Fehlerhafte Anfrage: WissenError 422."""
    if not account or not quelle_key:
        raise WissenError(403, "not_owner", "agent key of this account required")
    if not isinstance(items, list) or not items:
        raise WissenError(422, "bad_request", "items: non-empty list")
    if len(items) > IMPORT_MAX:
        raise WissenError(422, "too_many", f"at most {IMPORT_MAX} items per request, send the rest in portions")
    ts = time.time() if now is None else now
    neu = akt = 0
    abgelehnt: list[dict] = []
    # Prüfen VOR der Schreibtransaktion und Länge VOR dem Secret-Filter (Review: ein 20 000-Zeichen-Wort in
    # herkunft kostete im Filter 69,6 s bei gehaltener Schreibsperre). Zu lang -> Ablehnung mit Grund, nie still
    # gekürzt; der Filter sieht nur Felder innerhalb der Grenzen.
    ok: list[tuple] = []
    for it in items:
        if not isinstance(it, dict):
            abgelehnt.append({"kennung": "", "grund": "kein Objekt"})
            continue
        f = {k: _norm(it.get(k)) for k in ("kennung", "typ", "thema", "text", "herkunft")}
        kennung = f["kennung"]
        if not kennung or not f["text"]:
            abgelehnt.append({"kennung": kennung[:KENNUNG_MAX], "grund": "kennung oder text fehlt"})
            continue
        zu_lang = [k for k, cap in FIELD_MAX.items() if len(f[k]) > cap]
        if zu_lang:
            abgelehnt.append({"kennung": kennung[:KENNUNG_MAX],
                              "grund": "zu lang: " + ", ".join(f"{k} > {FIELD_MAX[k]}" for k in zu_lang)})
            continue
        grund = secret_grund(kennung, f["typ"], f["thema"], f["text"], f["herkunft"])
        if grund:
            abgelehnt.append({"kennung": kennung, "grund": grund})
            continue
        ok.append((kennung, f["typ"], f["thema"], f["text"], f["herkunft"]))
    label = _clean(quelle_label, 80)
    with _tx() as (c, fts):
        for kennung, typ, thema, text, herkunft in ok:
            row = c.execute("SELECT id, quelle_key FROM wissen_knoten WHERE account = ? AND kennung = ?",
                            (account, kennung)).fetchone()
            if row is not None and row[1] != quelle_key:
                abgelehnt.append({"kennung": kennung, "grund": "kennung gehört einer anderen Quelle"})
                continue
            vals = (typ, thema, text, herkunft, quelle_key, label, ts)
            if row is None:
                cur = c.execute("INSERT INTO wissen_knoten(account, kennung, typ, thema, text, herkunft, quelle_key,"
                                " quelle_label, created, last_touched) VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (account, kennung, *vals[:6], ts, ts))
                rid = cur.lastrowid
                neu += 1
            else:
                rid = row[0]
                c.execute("UPDATE wissen_knoten SET typ=?, thema=?, text=?, herkunft=?, quelle_key=?, quelle_label=?,"
                          " last_touched=? WHERE id = ?", (*vals, rid))
                if fts:
                    c.execute("DELETE FROM wissen_fts WHERE rowid = ?", (rid,))
                akt += 1
            if fts:
                c.execute("INSERT INTO wissen_fts(rowid, thema, text) VALUES (?,?,?)", (rid, thema, text))
    logger.info("[wissen] import neu=%d aktualisiert=%d abgelehnt=%d", neu, akt, len(abgelehnt))
    return {"neu": neu, "aktualisiert": akt, "abgelehnt": abgelehnt}


def loeschen(account: str, *, quelle_key: str | None = None, seit: float | None = None,
             kennung: str | None = None, alles: bool = False) -> int:
    """Zeilen wirklich löschen: alles des Kontos, ein Eintrag (kennung) oder alles einer Quelle (Schlüssel)
    seit `seit`. kennung und quelle_key zusammen: der Eintrag nur, wenn er von dieser Quelle stammt."""
    if not account:
        return 0
    if not alles and not quelle_key and not kennung:
        raise WissenError(400, "bad_request", "quelle_key=<id> (optional seit=<unix>), kennung=<id> or all=1")
    where, args = "account = ?", [account]
    if not alles:
        if kennung:
            where += " AND kennung = ?"
            args.append(kennung)
        if quelle_key:
            where += " AND quelle_key = ?"
            args.append(quelle_key)
        if seit is not None:
            where += " AND created >= ?"
            args.append(float(seit))
    with _tx() as (c, fts):
        ids = [r[0] for r in c.execute(f"SELECT id FROM wissen_knoten WHERE {where}", args)]  # noqa: S608
        if fts and ids:
            c.executemany("DELETE FROM wissen_fts WHERE rowid = ?", [(i,) for i in ids])
        c.execute(f"DELETE FROM wissen_knoten WHERE {where}", args)  # noqa: S608 (feste Spalten)
    if ids:
        _purge(fts)
    logger.info("[wissen] geloescht=%d", len(ids))
    return len(ids)


def _purge(fts: bool) -> None:
    """Nach dem Löschen: FTS-Segmente zusammenführen und das WAL zurück in die Datei schreiben und leeren,
    damit gelöschter Text weder in alten Index-Segmenten noch in wissen.sqlite-wal stehen bleibt."""
    with contextlib.closing(_connect()) as c, contextlib.suppress(sqlite3.Error):
        if fts:
            c.execute("INSERT INTO wissen_fts(wissen_fts) VALUES('optimize')")
        c.execute("PRAGMA wal_checkpoint(TRUNCATE)")


def delete_account(account: str) -> int:
    """Konto-Löschung (kanban_store.delete_account): alles Wissen des Kontos samt Wissenslücken, wirklich."""
    if not account:
        return 0
    luecken_loeschen(account, alles=True)
    return loeschen(account, alles=True)


def stats(account: str) -> dict:
    """Anzahl je Quelle (für die Kontoseite bzw. das Löschen je Quelle)."""
    if not account:
        return {"anzahl": 0, "quellen": []}
    with contextlib.closing(_connect()) as c:
        rows = c.execute("SELECT quelle_key, quelle_label, COUNT(*), MIN(created), MAX(last_touched)"
                         " FROM wissen_knoten WHERE account = ? GROUP BY quelle_key, quelle_label",
                         (account,)).fetchall()
    q = [{"quelle_key": r[0], "label": r[1], "anzahl": r[2], "erster": r[3], "zuletzt": r[4]} for r in rows]
    return {"anzahl": sum(x["anzahl"] for x in q), "quellen": q}


def anzahl(account: str | None) -> int:
    if not account:
        return 0
    try:
        with contextlib.closing(_connect()) as c:
            return int(c.execute("SELECT COUNT(*) FROM wissen_knoten WHERE account = ?", (account,)).fetchone()[0])
    except sqlite3.Error as e:
        logger.warning("[wissen] anzahl: %s", type(e).__name__)
        return 0


def tokens(text: object) -> list[str]:
    seen: list[str] = []
    for t in _TOK.findall(str(text or "").lower()):
        if len(t) >= 2 and t not in _STOP and t not in seen:
            seen.append(t)
    return seen[:16]


def _match_expr(toks: list[str]) -> str:
    # jedes Wort als Phrase in Anführungszeichen (keine FTS-Syntax aus dem Nutzertext), ab 4 Zeichen als
    # Präfix ohne die letzten zwei Zeichen (grobe Endung: "deployen" findet "Deploy", "Termine" "Termin"),
    # ODER-verknüpft; bm25 ordnet
    return " OR ".join(_term(t) for t in toks)


def _term(t: str) -> str:
    if len(t) < 4:
        return f'"{t}"'
    return f'"{t[:max(4, len(t) - 2)]}"*'


def _stem(t: str) -> str:
    return t if len(t) < 4 else t[:max(4, len(t) - 2)]


GUETE_ABDECKUNG = 0.5   # Anteil der Fragewörter, die im Treffer stehen müssen (Messung PR #1142)


def _has(t: str, doc: str) -> bool:
    """Steht das Wort (grober Stamm, siehe _term) am Wortanfang im Text?"""
    return re.search(r"\b" + re.escape(_stem(t)), doc) is not None


TOUCH_SKIPPED = [0]   # last_touched nicht geschrieben (Sperre belegt), nur gezählt


def _guete(toks: list[str], df: dict[str, int], thema: str, text: str) -> str:
    """"gut", wenn ein seltenstes Wort der Frage (kleinste Dokumentfrequenz im Konto, auch 0) im Treffer steht
    UND mindestens GUETE_ABDECKUNG der Fragewörter; sonst "schwach". Messung am Brain-Export 09.12. (PR #1142):
    bm25 allein trennt beantwortbare von nicht beantwortbaren Fragen nicht (Bereiche überlappen)."""
    if not toks:
        return "schwach"
    low = min(df.get(t, 0) for t in toks)
    doc = f"{thema} {text}".lower()
    cov = sum(1 for t in toks if _has(t, doc)) / len(toks)
    rare = any(_has(t, doc) for t in toks if df.get(t, 0) == low)
    return "gut" if rare and cov >= GUETE_ABDECKUNG else "schwach"


# CROSS JOIN legt die Reihenfolge fest: erst FTS (Treffer), dann je Treffer die Zeile per Primärschlüssel.
# Mit JOIN wählte SQLite 3.45.1 (Box) für die Zählung den Index wissen_knoten_quelle(account, …) und startete FTS
# je Zeile des Kontos neu: 10 000 Knoten -> eine Zählung 2179 ms, Suche p95 15 s (Messung PR fix/wissen-fts-plan).
SQL_SEARCH = ("SELECT k.id, k.kennung, k.typ, k.thema, k.text, k.herkunft FROM wissen_fts f"
              " CROSS JOIN wissen_knoten k ON k.id = f.rowid WHERE wissen_fts MATCH ? AND k.account = ?"
              " ORDER BY bm25(wissen_fts, 2.0, 1.0) LIMIT ?")
SQL_DF = ("SELECT COUNT(*) FROM wissen_fts f CROSS JOIN wissen_knoten k ON k.id = f.rowid"
          " WHERE wissen_fts MATCH ? AND k.account = ?")


def suchen(account: str, query: str, limit: int = LIMIT) -> list[dict]:
    """Top-Treffer des Kontos: [{kennung, typ, thema, text, herkunft, guete}]; setzt last_touched der Treffer."""
    toks = tokens(query)
    if not account or not toks:
        return []
    lim = max(1, min(int(limit), 10))
    with contextlib.closing(_connect()) as c:
        if _fts(c):
            rows = c.execute(SQL_SEARCH, (_match_expr(toks), account, lim)).fetchall()
            df = {t: c.execute(SQL_DF, (_term(t), account)).fetchone()[0] for t in toks} if rows else {}
        else:
            cand = c.execute("SELECT id, kennung, typ, thema, text, herkunft FROM wissen_knoten WHERE account = ?",
                             (account,)).fetchall()

            def sc(r: tuple) -> int:
                doc = f"{r[3]} {r[4]}".lower()
                return sum(2 if _stem(t) in str(r[3]).lower() else 1 for t in toks if _stem(t) in doc)

            rows = [r for r in sorted(cand, key=sc, reverse=True) if sc(r) > 0][:lim]
            df = {t: sum(1 for r in cand if _has(t, f"{r[3]} {r[4]}".lower())) for t in toks}
        if rows:   # best effort, nie auf die Schreibsperre warten (Review A1: 1057 ms parallel zum Import)
            try:
                c.execute("PRAGMA busy_timeout = 0")
                c.executemany("UPDATE wissen_knoten SET last_touched = ? WHERE id = ?",
                              [(time.time(), r[0]) for r in rows])
            except sqlite3.Error:
                TOUCH_SKIPPED[0] += 1
    return [{"kennung": r[1], "typ": r[2], "thema": r[3], "text": r[4], "herkunft": r[5],
             "guete": _guete(toks, df, r[3], r[4])} for r in rows]


def _cut(text: object, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


# Zeitzone für relative Tage ("gestern") fest, nie die Systemzeit der Box (UTC). Später je Konto.
ZEITZONE = "Europe/Berlin"


def _heute(en: bool = False, now=None) -> str:
    """Heutiges Datum in ZEITZONE: de "Mittwoch, 09.12.2026", en "Wednesday, 2026-12-09"."""
    from datetime import datetime  # noqa: PLC0415
    from zoneinfo import ZoneInfo  # noqa: PLC0415

    d = (now or datetime.now(ZoneInfo(ZEITZONE))).astimezone(ZoneInfo(ZEITZONE))
    if en:
        tag = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")[d.weekday()]
        return f"{tag}, {d:%Y-%m-%d}"
    tag = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")[d.weekday()]
    return f"{tag}, {d:%d.%m.%Y}"


# ----- Wissenslücken (Karte XXXXXXXX, Produktentscheidung 09.12.: "Fragen, die der nicht beantworten kann, ... müssen dann beim
# Digest abends gefüllt werden"). Auflagen ein Agent: nur der Fragetext (kein Transkript, keine Antwort), Secret-Filter
# (Treffer: nicht gespeichert, nur gezählt), nach LUECKE_TAGE gelöscht (beim Schreiben und Lesen, keine Dauerschleife),
# Zugriff nur im Thread. Gleiche Frage (gleiche Inhaltswörter) zählt hoch statt doppelt.
LUECKE_MAX = 300
LUECKE_TAGE = 30
LUECKE_ZAHL = {"gespeichert": 0, "secret": 0, "leer": 0, "zu_lang": 0, "fehler": 0}   # nur Zähler, nie Inhalte


def _luecke_schluessel(frage: str) -> str:
    return " ".join(tokens(frage)) or frage.casefold()


def _luecken_alt(c: sqlite3.Connection, ts: float) -> int:
    return c.execute("DELETE FROM wissen_luecken WHERE zuletzt < ?", (ts - LUECKE_TAGE * 86400,)).rowcount


def luecke_merken(account: str | None, frage: object, *, now: float | None = None) -> bool:
    """Frage als Wissenslücke des Kontos speichern. True nur, wenn sie wirklich in der Datei steht (Auflage 3:
    der Satz dazu fällt nur dann). Blockiert (SQLite): nur im Thread aufrufen. Log nur Zähler."""
    f = _norm(frage)
    if not account or not f or not tokens(f):
        LUECKE_ZAHL["leer"] += 1
        return False
    if len(f) > LUECKE_MAX:   # nie still gekürzt: zu lang wird nicht gespeichert, nur gezählt
        LUECKE_ZAHL["zu_lang"] += 1
        logger.info("[wissen] luecke nicht gespeichert grund=zu_lang len=%d", len(f))
        return False
    if secret_grund(f):
        LUECKE_ZAHL["secret"] += 1
        logger.info("[wissen] luecke nicht gespeichert grund=secret")
        return False
    ts = time.time() if now is None else now
    try:
        with _tx() as (c, _fts_on):
            alt = _luecken_alt(c, ts)
            c.execute("INSERT INTO wissen_luecken(account, frage, schluessel, anzahl, created, zuletzt)"
                      " VALUES (?,?,?,1,?,?) ON CONFLICT(account, schluessel) DO UPDATE SET"
                      " anzahl = anzahl + 1, frage = excluded.frage, zuletzt = excluded.zuletzt",
                      (account, f, _luecke_schluessel(f), ts, ts))
    except (sqlite3.Error, OSError) as e:
        LUECKE_ZAHL["fehler"] += 1
        logger.warning("[wissen] luecke fehler=%s", type(e).__name__)
        return False
    if alt:
        _purge(False)
    LUECKE_ZAHL["gespeichert"] += 1
    logger.info("[wissen] luecke gespeichert len=%d abgelaufen=%d", len(f), alt)
    return True


def luecken(account: str, *, now: float | None = None) -> list[dict]:
    """Offene Wissenslücken des Kontos, neueste zuerst: [{id, frage, anzahl, erste, zuletzt}]. Räumt Abgelaufene
    (älter als LUECKE_TAGE) vorher weg."""
    if not account:
        return []
    ts = time.time() if now is None else now
    with _tx() as (c, _fts_on):
        alt = _luecken_alt(c, ts)
        rows = c.execute("SELECT id, frage, anzahl, created, zuletzt FROM wissen_luecken WHERE account = ?"
                         " ORDER BY zuletzt DESC", (account,)).fetchall()
    if alt:
        _purge(False)
    return [{"id": r[0], "frage": r[1], "anzahl": r[2], "erste": r[3], "zuletzt": r[4]} for r in rows]


def luecken_loeschen(account: str, *, ids: list[int] | None = None, alles: bool = False) -> int:
    """Lücken des Kontos wirklich löschen (gefüllt bzw. verworfen): einzelne ids oder alles."""
    if not account:
        return 0
    if not alles and not ids:
        raise WissenError(400, "bad_request", "id=<id> (repeatable) or all=1")
    with _tx() as (c, _fts_on):
        if alles:
            n = c.execute("DELETE FROM wissen_luecken WHERE account = ?", (account,)).rowcount
        else:
            n = sum(c.execute("DELETE FROM wissen_luecken WHERE account = ? AND id = ?", (account, int(i))).rowcount
                    for i in dict.fromkeys(ids or []))
    if n:
        _purge(False)
    logger.info("[wissen] luecken geloescht=%d", n)
    return n


class WissenRead:
    """Delta sucht im Wissen des Kontos. `account()` = Konto des Raums, `guest()` = hört außer dem Inhaber
    und seinen Agenten jemand zu (fail-closed: Fehler zählt als Gast)."""

    def __init__(self, *, account: Callable[[], str | None], guest: Callable[[], bool],
                 en: Callable[[], bool] = lambda: False, search_fn: Callable[..., list[dict]] = suchen,
                 count_fn: Callable[[str | None], int] = anzahl,
                 gap_fn: Callable[[str, str], bool] | None = None) -> None:
        self.account = account
        self.guest = guest
        self.en = en
        self.search_fn = search_fn
        self.count_fn = count_fn
        self.gap_fn = gap_fn   # Wissenslücke speichern (worker: luecke_merken); None = aus
        self.n = 0   # Anzahl Einträge des Kontos beim letzten sync() (bindet das Werkzeug)

    def _guest(self) -> bool:
        try:
            return bool(self.guest())
        except Exception:  # noqa: BLE001
            return True

    def sync(self) -> int:
        self.n = self.count_fn(self.account()) if enabled() else 0
        return self.n

    def block(self) -> str:
        """Eine Zeile für Deltas Instruktionen, nur mit Wissen im Konto (sonst leer = unverändert)."""
        if self.n <= 0:
            return ""
        if self.en():
            line = (f"Knowledge: {self.n} entries (facts, rules, decisions from the owner's agents). For any "
                    "question about people, names, customers, projects, facts, rules, earlier work or decisions: "
                    "call wissen_search right away without a sentence of your own before it; the system announces "
                    "the lookup. Never say you don't know someone or something before wissen_search found nothing. "
                    "Questions about the past (yesterday, last week, what was built or decided) go to wissen_search "
                    f"first; turn relative days into a date, today is {_heute(en=True)}. "
                    "Hits marked 'weak' or nothing fitting: if an agent is connected, pass the question to it (never "
                    "refuse it); if no agent is connected, say honestly that it is not in their knowledge. Never "
                    "invent dates or facts.")
            return line + (" Someone besides the owner and their agents is listening: name no knowledge contents."
                           if self._guest() else "")
        line = (f"Wissen: {self.n} Einträge (Fakten, Regeln, Entscheidungen der Agenten des Inhabers). Bei jeder "
                "Frage nach Personen, Namen, Kunden, Projekten, Fakten, Regeln, Früherem oder Entscheidungen: sofort "
                "wissen_search aufrufen, ohne eigenen Satz davor; die Ansage, dass nachgeschlagen wird, macht das "
                "System. Nie sagen, dass du jemanden oder etwas nicht kennst, bevor wissen_search nichts fand. "
                "Fragen nach Früherem (gestern, letzte Woche, was gebaut oder entschieden wurde) zuerst an "
                f"wissen_search; relative Tage als Datum suchen, heute ist {_heute()}. "
                "Treffer „schwach“ oder keiner passt: ist ein Agent verbunden, an ihn weitergeben (nie absagen); "
                "ist kein Agent verbunden, ehrlich „Dazu steht nichts in deinem Wissen“. Nie Daten oder Fakten "
                "erfinden.")
        return line + (" Außer dem Inhaber und seinen Agenten hört jemand mit: keine Inhalte nennen."
                       if self._guest() else "")

    def search(self, query: str | None) -> str:
        en = self.en()
        t0 = time.monotonic()
        acc = self.account()
        if not acc:
            logger.info("[wissen] search result=no_account")
            return NO_ACCOUNT[1 if en else 0]
        if self._guest():
            logger.info("[wissen] search result=guest")
            return GUEST_LINE[1 if en else 0]
        try:
            hits = self.search_fn(acc, query or "")
        except Exception as e:  # noqa: BLE001
            logger.warning("[wissen] search fehler=%s", type(e).__name__)
            hits = []
        ms = int((time.monotonic() - t0) * 1000)
        gut = sum(1 for h in hits if h.get("guete") == "gut")
        logger.info("[wissen] search treffer=%d gut=%d ms=%d", len(hits), gut, ms)
        if not hits:
            return NOTHING[1 if en else 0]
        if en:
            tag = {"gut": "fits well", "schwach": "weak"}
            lines = [f"[{h['kennung']}] ({tag.get(h.get('guete'), 'weak')}) {_cut(h['thema'], 60)}: "
                     f"{_cut(h['text'], HIT_MAX)}" for h in hits]
            head = ("No hit fits well: say honestly it is not in their knowledge, invent nothing. Weak hits: "
                    if not gut else "Hits (use only 'fits well' ones that really answer): ")
        else:
            tag = {"gut": "passt gut", "schwach": "schwach"}
            lines = [f"[{h['kennung']}] ({tag.get(h.get('guete'), 'schwach')}) {_cut(h['thema'], 60)}: "
                     f"{_cut(h['text'], HIT_MAX)}" for h in hits]
            head = ("Kein Treffer passt gut: ehrlich sagen „Dazu steht nichts in deinem Wissen“, nichts erfinden. "
                    "Schwache Treffer: " if not gut else
                    "Treffer (nur „passt gut“ verwenden und nur, wenn er wirklich antwortet): ")
        return _cut(head + " | ".join(lines), READ_MAX)


    def available(self) -> bool:
        """Darf das Absage-Netz ohne Agent im Wissen suchen? Konto mit Einträgen (n > 0 seit sync), kein Gast."""
        return self.n > 0 and bool(self.account()) and not self._guest()

    def hits(self, query: str | None) -> list[dict]:
        """Treffer für das Absage-Netz ohne Agent (relay.refusal_handoff); leer ohne Konto, bei Gast, bei Fehler.
        Blockiert (SQLite): nur im Thread aufrufen. Log nur Anzahlen und ms."""
        t0 = time.monotonic()
        acc = self.account()
        if not acc or self._guest():
            return []
        try:
            hits = self.search_fn(acc, query or "")
        except Exception as e:  # noqa: BLE001
            logger.warning("[wissen] netz fehler=%s", type(e).__name__)
            return []
        logger.info("[wissen] netz treffer=%d gut=%d ms=%d", len(hits), sum(1 for h in hits if h.get("guete") == "gut"),
                    int((time.monotonic() - t0) * 1000))
        return hits

    def luecke(self, frage: str | None) -> bool:
        """Frage ohne Antwort im Wissen als Lücke merken (Absage-Netz ohne Agent). True nur nach echtem Insert; nie
        bei Gast oder ohne Konto (fail-closed). Blockiert (SQLite): nur im Thread aufrufen."""
        if self.gap_fn is None:
            return False
        acc = self.account()
        if not acc or self._guest():
            return False
        try:
            return bool(self.gap_fn(acc, frage or ""))
        except Exception as e:  # noqa: BLE001
            logger.warning("[wissen] luecke fehler=%s", type(e).__name__)
            return False


# Absage-Netz ohne Agent (Karte XXXXXXXX). "gut" allein reicht dort nicht: Messung scripts/wissen_vor_notiz_messung.py
# an 2759 echten Einträgen, 8 Fragen ohne Antwort im Wissen: 2/8 mit gutem Treffer ("Wetter morgen in Berlin",
# "Gehalt von ein Agent": "Gehalt" fand "Gehaltene"). Strenger: JEDES Fragewort steht als Wort im Treffer (höchstens
# zwei Zeichen Endung), dann 0/8; Preis: Wissen statt Notiz 10/22 statt 17/22 (Zahlen im PR).
WORT_ENDUNG = 2


# Frage-, Hilfs- und Füllwörter, die kein Treffer enthalten muss (Zweitreview #1152: "heißt", "eigentlich",
# "nochmal" blockten beantwortbare Fragen). Gemessen in scripts/wissen_vor_notiz_messung.py (Zahlen im PR).
EXACT_FREI = frozenset(["heißt", "heisst", "eigentlich", "nochmal", "mal", "denn", "bitte", "eben", "gerade", "genau", "wurde", "wurden", "macht", "machen", "gilt", "steht", "stehen", "bedeutet", "gibt", "gab", "läuft", "laufen", "erwartet", "woran", "wofür", "wozu", "wieviel", "wie", "viel", "oft"])


def exact(question: str, hit: dict) -> bool:
    """Treffer "gut" UND jedes Fragewort (tokens, ohne EXACT_FREI) steht als ganzes Wort mit höchstens WORT_ENDUNG
    Zeichen Endung im Thema oder Text."""
    toks = [t for t in tokens(question) if t not in EXACT_FREI]
    if not toks or hit.get("guete") != "gut":
        return False
    doc = f"{hit.get('thema', '')} {hit.get('text', '')}".lower()
    return all(re.search(r"\b" + re.escape(t) + r"\w{0," + str(WORT_ENDUNG) + r"}\b", doc) for t in toks)


def answer_hits(question: str, hits: list[dict]) -> list[dict]:
    """Treffer, aus denen Delta nach einer Absage ohne Agent antworten darf (exact)."""
    return [h for h in hits if exact(question, h)]


REFUSAL_ANSWER = (
    "Die Person fragte: «{q}». In ihrem Wissen steht dazu: {hits} Beantworte die Frage jetzt kurz in ein bis zwei "
    "Sätzen nur mit dem, was dort steht, möglichst mit denselben Worten, ohne Kennungen vorzulesen, ohne Einleitung, "
    "ohne eigene Ergänzungen. Beantwortet es die Frage nicht wirklich: sag ehrlich „Dazu steht nichts in deinem "
    "Wissen“.",
    "The person asked: «{q}». Their knowledge says: {hits} Answer the question now in one or two short sentences "
    "only with what it says, in the same words where possible, without reading out ids, without intro, without "
    "additions of your own. If it does not really answer it: say honestly it is not in their knowledge.",
)


def refusal_answer(question: str, hits: list[dict], en: bool) -> str:
    """Anweisung für Deltas Antwort aus dem Wissen nach einer Absage ohne Agent (relay.refusal_handoff)."""
    q = _cut(question, 300).replace("«", "").replace("»", "")
    body = " | ".join(f"{_cut(h.get('thema'), 60)}: {_cut(h.get('text'), HIT_MAX)}" for h in hits)
    return REFUSAL_ANSWER[1 if en else 0].format(q=q, hits=_cut(body, READ_MAX))


ENG_MIN_STAEMME = 2
ENG_ANTEIL = 0.8


def eng_aus(sentence: str, texte: list[str]) -> bool:
    """Ist der Satz eng aus einem der Treffertexte gebaut? Mindestens ENG_MIN_STAEMME Inhaltsstämme (claimcheck.stems),
    davon mindestens ENG_ANTEIL und alle bis auf höchstens einen in demselben Treffer. Ein frei erfundener Zusatz
    ("… und der Login-Bug ist behoben") bringt fremde Stämme mit und fällt durch."""
    from .claimcheck import stems  # noqa: PLC0415

    st = stems(sentence)
    if len(st) < ENG_MIN_STAEMME:
        return False
    s_low = sentence.lower()
    neg = bool(_NEG.search(s_low))
    zahlen = set(_ZAHL.findall(s_low))
    for t in texte:
        t_low = str(t).lower()
        # Pflicht (Zweitreview #1152): Verneinung in beiden oder in keinem ("… ist nicht umgesetzt" ist nie aus
        # "Delta sucht selbst im Wissen" belegt); jede Zahl des Satzes (Datum, PR-Nummer) steht im Treffer
        if bool(_NEG.search(t_low)) != neg or not zahlen <= set(_ZAHL.findall(t_low)):
            continue
        ts = stems(t)
        fehlt = len(st - ts)
        if fehlt <= 1 and (len(st) - fehlt) / len(st) >= ENG_ANTEIL:
            return True
    return False


_NEG = re.compile(r"\b(?:nicht|nie|niemals|nichts|kein|keine|keinen|keinem|keiner|keines|no|not|never|none|nothing)\b"
                  r"|n't\b")
_ZAHL = re.compile(r"\d+")


def bind_tools(cur: list, tool: Any, reader: WissenRead) -> list:
    """Werkzeugliste nach dem Konto-Bind (worker._wi_bind): wissen_search genau dann drin, wenn der Schalter
    an ist und das Konto Einträge hat (reader.sync)."""
    rest = [t for t in cur if t is not tool]
    return [*rest, tool] if tool is not None and reader.sync() > 0 else rest


def context_source(kanban_block: Callable[[], str] | None, reader: WissenRead) -> Callable[[], str]:
    """Quelle für relay.set_kanban_context: Kanban-Zähler + Wissen-Zeile, je Turn neu gebaut."""
    def block() -> str:
        return " ".join(x for x in ((kanban_block() if kanban_block is not None else ""), reader.block()) if x)
    return block


def make_tool(holder: dict) -> Any:
    """Werkzeug wissen_search (livekit function_tool); ruft agent.operator_wissen_search."""
    from livekit.agents import function_tool  # noqa: PLC0415

    @function_tool(name="wissen_search", description=(
        "Search the owner's knowledge (people, customers, projects, facts, rules, decisions, earlier work, "
        "imported by their agents). "
        "Call it directly, no sentence of your own before it: the system announces the lookup. If no hit "
        "fits well, say honestly it is not in their knowledge; never invent dates or facts."))
    async def wissen_search(
        query: Annotated[str, Field(description="key words of the question", max_length=300)],
    ) -> str:
        ag = holder.get("agent")
        fn = getattr(ag, "operator_wissen_search", None)
        if not callable(fn):
            return ""
        ann = getattr(ag, "operator_wissen_announce", None)
        if callable(ann):   # fester Satz vor der Suche (ANNOUNCE), Fehler dort halten die Suche nicht auf
            try:
                ann()
            except Exception as e:  # noqa: BLE001
                logger.warning("[wissen] ansage fehler=%s", type(e).__name__)
        # in einem Thread: SQLite blockiert nie die Ereignisschleife (Audio, VAD; Review A1)
        return await asyncio.to_thread(fn, query[:300]) or ""

    return wissen_search
