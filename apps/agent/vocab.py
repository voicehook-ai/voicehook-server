"""Eigenes Vokabular für die Spracherkennung je Konto (Produktentscheidung 18.10.2026).

Vorbild Inhabers lokales Setup: Wortliste (Fachbegriffe, Namen) geht bei jeder Erkennung
an die STT, dazu eine harte Korrektur-Liste (bekannte Fehlhörung -> richtiger Begriff),
deterministisch auf das Nutzer-Transkript angewandt. Lernt nur dazu, löscht nie.

  GET  /api/me/vocab   nur angemeldet, eigenes Konto -> {terms, fixes, limits}
  POST /api/me/vocab   {terms?: [..], fixes?: [{wrong, right}]} fügt hinzu, Doppelte
                       (Groß/Klein egal) werden ignoriert. Eine Korrektur trägt den richtigen
                       Begriff zusätzlich in die Wortliste ein.
  POST /api/me/vocab/delete  {terms?: [..], fixes?: [wrong, ..]} löscht eigene Einträge
                       (Kontoseite /account, Produktentscheidung 19.10.; nur der angemeldete Mensch).
                       Beide stoßen danach die Worker laufender Calls dieses Kontos an
                       (notify_account, Bug 22.10.), wie der Operator-Weg unten.
  POST /api/bridge/vocab  Operator-Agent eines Calls (Produktentscheidung 19.10.), ohne Login des Menschen:
                       Bearer = Bridge-/MCP-Session, LiveKit-Token einer CLI (vh.role agent) oder
                       nach dessen Ablauf der Pump-Token ihres Helfer-Hubs.
                       Fügt dem Konto des ZAHLERS dieses Calls hinzu (nur hinzufügen), höchstens
                       OP_BATCH je Anfrage, OP_PER_ROOM je Call, OP_LIMIT Anfragen je OP_WINDOW.
                       Antwort nur Anzahlen, nie die Liste des Kontos. Audit: vocab_audit
                       (nur Metadaten). Danach stößt der Server den Worker an (Topic vh.vocab,
                       vom Server, leer): Korrekturen sofort, Normal auch die Deepgram-Keyterms
                       (Stream verbindet in einer Sprechpause neu); Live-Wortliste ab dem nächsten Call.

Erkennung (worker.py, beim Job-Start, Konto = Zahler bzw. angemeldeter Ersteller des Raums,
serverseitig aus derselben SQLite, nie über Raum-Metadaten):
  Normal: Deepgram nova-3 `keyterm` (deepgram_keyterms), Korrektur im stt_node (relay.py).
  Live:   Wortliste als Block in der System-Instruktion (live_block), Korrektur im
          user_input_transcribed vor dem Weiterreichen an Browser und Agenten.

Grenzen (begründet, nicht erfunden):
  Deepgram Keyterm Prompting (developers.deepgram.com/docs/keyterm, gelesen 18.10.2026):
  "up to 100" Begriffe, "limited to 500 tokens per request" -> DG_MAX_TERMS, DG_MAX_TOKENS.
  Gespeichert werden mehr (MAX_TERMS), weil Live die ganze Liste im Prompt bekommt:
  500 Begriffe x 50 Zeichen sind höchstens ~6k Token, ein kleiner Teil des Gemini-Live-
  Kontexts, der bei jeder Antwort mitläuft. TERM_MAX: ein Begriff ist ein Name oder eine
  kurze Phrase (Keyterm), kein Satz.

Speicher: $VOICEHOOK_STATE_DIR/billing.sqlite (wie user_styles), Tabelle
user_vocab(account_id PK, terms JSON, fixes JSON, updated_at). CREATE TABLE IF NOT EXISTS.
Logs nur Anzahlen, nie Begriffe (Datenschutz: Vokabular ist privat).
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import threading
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from .billing import db

logger = logging.getLogger("voicehook.vocab")

router = APIRouter()

MAX_TERMS = 500
MAX_FIXES = 500
TERM_MAX = 50           # Zeichen je Begriff bzw. je Seite einer Korrektur
DG_MAX_TERMS = 100      # Deepgram: "up to 100" Keyterms

# Produkt-Standard-Vokabular (Produktentscheidung 29.10.): Marken, Namen und Fachbegriffe, die in jedem Call
# vorkommen; immer an die Keyterms (nova-3) und den Gemini-Live-Block, zusätzlich zum Konto-
# Vokabular, pro Call per `vocab add` erweiterbar. Reihenfolge = Vorrang im Keyterm-Budget.
PRODUCT_TERMS: tuple[str, ...] = (
    "Gemini", "Acme", "Talents", "Zapmail", "n8n", "Lemlist", "Delta", "voicehook",
    "Produkt", "devbox", "Router", "Mondal",
    "PartnerHub", "Nordwerk", "Prüfschritt",
)
DG_MAX_TOKENS = 500     # Deepgram: "500 tokens per request"
MAX_BODY = 200_000      # Bytes: volle Listen (2 x 500 x 50 Zeichen + JSON) passen

_SCHEMA = """
CREATE TABLE IF NOT EXISTS user_vocab (
    account_id TEXT PRIMARY KEY,
    terms TEXT NOT NULL,
    fixes TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vocab_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    account_id TEXT NOT NULL,
    room TEXT,
    source TEXT NOT NULL,
    actor TEXT,
    terms_added INTEGER NOT NULL DEFAULT 0,
    fixes_added INTEGER NOT NULL DEFAULT 0,
    removed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS vocab_audit_room ON vocab_audit(room);
"""
_INIT_LOCK = threading.Lock()
_INIT_PATHS: set[str] = set()


def _connect():  # noqa: ANN202
    conn = db.connect()
    key = str(db.db_path())
    if key not in _INIT_PATHS:
        with _INIT_LOCK:
            if key not in _INIT_PATHS:
                conn.executescript(_SCHEMA)
                _INIT_PATHS.add(key)
    return conn


class VocabError(ValueError):
    """Eintrag hat die falsche Form (-> 422)."""


_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")


def clean_term(raw: Any) -> str:
    """Begriff: Text, Leerraum zusammengezogen, 1..TERM_MAX Zeichen, keine Steuerzeichen."""
    if not isinstance(raw, str):
        raise VocabError("term: text expected")
    t = " ".join(raw.split())
    if not t:
        raise VocabError("term: empty")
    if len(t) > TERM_MAX:
        raise VocabError(f"term: too long (max {TERM_MAX})")
    if _CTRL_RE.search(t):
        raise VocabError("term: control characters")
    return t


def _key(t: str) -> str:
    return t.casefold()


@dataclass
class Vocab:
    terms: list[str] = field(default_factory=list)
    fixes: list[tuple[str, str]] = field(default_factory=list)  # (falsch, richtig)

    def __bool__(self) -> bool:
        return bool(self.terms or self.fixes)


# ----- Speicher -------------------------------------------------------------------
def load(account_id: str | None) -> Vocab:
    if not account_id:
        return Vocab()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT terms, fixes FROM user_vocab WHERE account_id = ?", (account_id,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return Vocab()
    return Vocab(list(json.loads(row["terms"])), [(w, r) for w, r in json.loads(row["fixes"])])


def merge(cur: Vocab, terms: list[str], fixes: list[tuple[str, str]]) -> tuple[Vocab, int, int]:
    """Nur hinzufügen: Doppelte (casefold) ignorieren, eine schon bekannte Fehlhörung behält
    ihr Ziel. Richtiger Begriff einer Korrektur kommt in die Wortliste. -> (neu, +Begriffe,
    +Korrekturen). VocabError, wenn eine Grenze überschritten würde (nichts gespeichert)."""
    out_terms = list(cur.terms)
    out_fixes = list(cur.fixes)
    seen_t = {_key(t) for t in out_terms}
    seen_f = {_key(w) for w, _ in out_fixes}
    add_t = add_f = 0

    def _add_term(t: str) -> None:
        nonlocal add_t
        if _key(t) not in seen_t:
            seen_t.add(_key(t))
            out_terms.append(t)
            add_t += 1

    for t in terms:
        _add_term(t)
    for w, r in fixes:
        if _key(w) not in seen_f:
            seen_f.add(_key(w))
            out_fixes.append((w, r))
            add_f += 1
        _add_term(r)
    if len(out_terms) > MAX_TERMS:
        raise VocabError(f"too many terms (max {MAX_TERMS})")
    if len(out_fixes) > MAX_FIXES:
        raise VocabError(f"too many corrections (max {MAX_FIXES})")
    return Vocab(out_terms, out_fixes), add_t, add_f


def _audit(conn, account_id: str, source: str, *, room: str | None = None, actor: str | None = None,  # noqa: ANN001
           terms: int = 0, fixes: int = 0, removed: int = 0) -> None:
    """Eine Audit-Zeile, nur Metadaten (wer, wo, wie viele), nie Begriffe."""
    conn.execute(
        "INSERT INTO vocab_audit (at, account_id, room, source, actor, terms_added, fixes_added, removed)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (db._now(), account_id, room, source, actor, terms, fixes, removed))


def _read(conn, account_id: str) -> Vocab:  # noqa: ANN001
    row = conn.execute("SELECT terms, fixes FROM user_vocab WHERE account_id = ?", (account_id,)).fetchone()
    return Vocab(list(json.loads(row["terms"])), [(w, r) for w, r in json.loads(row["fixes"])]) \
        if row else Vocab()


def _write(conn, account_id: str, v: Vocab) -> None:  # noqa: ANN001
    conn.execute(
        "INSERT INTO user_vocab (account_id, terms, fixes, updated_at) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(account_id) DO UPDATE SET terms = excluded.terms,"
        " fixes = excluded.fixes, updated_at = excluded.updated_at",
        (account_id, json.dumps(v.terms, ensure_ascii=False),
         json.dumps([list(p) for p in v.fixes], ensure_ascii=False), db._now()),
    )


def add(account_id: str, terms: list[str], fixes: list[tuple[str, str]], *, source: str = "account",
        room: str | None = None, actor: str | None = None) -> tuple[Vocab, int, int]:
    """merge() unter Schreibsperre speichern (zwei Geräte gleichzeitig verlieren nichts).
    Jede wirksame Änderung bekommt eine Audit-Zeile (source account | operator)."""
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            new, add_t, add_f = merge(_read(conn, account_id), terms, fixes)
            if add_t or add_f:
                _write(conn, account_id, new)
                _audit(conn, account_id, source, room=room, actor=actor, terms=add_t, fixes=add_f)
            conn.execute("COMMIT")
            return new, add_t, add_f
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def remove(account_id: str, terms: list[str], wrongs: list[str]) -> tuple[Vocab, int]:
    """Eigene Einträge löschen (Kontoseite): Begriffe und Korrekturen (über die Fehlhörung),
    Groß/Klein egal. Unbekanntes wird ignoriert. -> (neu, Anzahl gelöscht)."""
    drop_t = {_key(t) for t in terms}
    drop_f = {_key(" ".join(w.split())) for w in wrongs}
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = _read(conn, account_id)
            new = Vocab([t for t in cur.terms if _key(t) not in drop_t],
                        [(w, r) for w, r in cur.fixes if _key(" ".join(w.split())) not in drop_f])
            gone = len(cur.terms) - len(new.terms) + len(cur.fixes) - len(new.fixes)
            if gone:
                _write(conn, account_id, new)
                _audit(conn, account_id, "account", removed=gone)
            conn.execute("COMMIT")
            return new, gone
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def room_added(room: str) -> int:
    """Einträge, die Operatoren in diesem Call schon hinzugefügt haben (Audit)."""
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COALESCE(SUM(terms_added + fixes_added), 0) FROM vocab_audit"
            " WHERE room = ? AND source = 'operator'", (room,)).fetchone()
    finally:
        conn.close()
    return int(row[0] or 0)


def room_payer(room: str) -> str | None:
    """Konto, dessen Vokabular der Worker dieses Raums lädt: wie worker.py (aktive Wallet-
    Bindung = Zahler, sonst angemeldeter Ersteller aus free_rooms). Serverseitig, aus der DB."""
    from . import freetier

    bound = db.room_binding(room)
    if bound and bound[2] == "active":
        return bound[0]
    return freetier.room_account(room)


# ----- Anwendung ------------------------------------------------------------------
class Fixer:
    """Korrektur-Liste als EIN regulärer Ausdruck: ganze Wörter (Unicode-Wortgrenzen),
    Groß/Klein egal, Leerraum in Phrasen flexibel, längste Fehlhörung zuerst. Ein Durchgang:
    ein eingesetzter Begriff wird nie erneut ersetzt. Ersetzt wird genau durch den
    gespeicherten Begriff (Schreibweise wie eingetragen, z. B. Markennamen klein).

    `terms` (Wortliste): jeder Begriff ist zusätzlich seine eigene Korrektur, nur für die
    Schreibweise (Bug 22.10., Inhaber: "JEV" eingetragen). Deepgram-Keyterms heben einen
    Begriff nur an, die Ausgabe "may not exactly match the keyterm's formatting"
    (developers.deepgram.com/docs/keyterm, gelesen 22.10.2026): "Jev" -> "JEV". Eine echte
    Korrektur mit derselben Fehlhörung hat Vorrang."""

    def __init__(self, fixes: list[tuple[str, str]], terms: list[str] | tuple[str, ...] = ()) -> None:
        self._map = {_key(" ".join(t.split())): t for t in terms}
        self._map.update({_key(" ".join(w.split())): r for w, r in fixes})
        self._re: re.Pattern[str] | None = None
        if self._map:
            alts = sorted(self._map, key=len, reverse=True)
            body = "|".join(r"\s+".join(re.escape(p) for p in a.split(" ")) for a in alts)
            self._re = re.compile(rf"(?<!\w)(?:{body})(?!\w)", re.IGNORECASE)

    def __bool__(self) -> bool:
        return self._re is not None

    def __call__(self, text: str) -> str:
        if self._re is None or not text:
            return text
        return self._re.sub(lambda m: self._map.get(_key(" ".join(m.group(0).split())), m.group(0)), text)


def _tokens(term: str) -> int:
    """Grobe, eher hohe Token-Schätzung (Deepgram nennt keinen Tokenizer): je Wort
    mindestens 1, lange Wörter ~1 Token je 3 Zeichen."""
    return sum(max(1, math.ceil(len(w) / 3)) for w in term.split())


def deepgram_keyterms(v: Vocab) -> list[str]:
    """Keyterms für nova-3 in Deepgram-Grenzen: erst Ziele der Korrekturen (belegte
    Fehlhörungen), dann die Wortliste in ihrer Reihenfolge; Rest fällt nur hier weg."""
    out: list[str] = []
    seen: set[str] = set()
    budget = DG_MAX_TOKENS
    for t in list(PRODUCT_TERMS) + [r for _, r in v.fixes] + v.terms:
        k = _key(t)
        if k in seen:
            continue
        cost = _tokens(t)
        if len(out) >= DG_MAX_TERMS or cost > budget:
            continue
        seen.add(k)
        out.append(t)
        budget -= cost
    return out


def live_block(v: Vocab, *, en: bool = False) -> str:
    """Block für die Gemini-Live-System-Instruktion; leer ohne Wortliste."""
    seen: set[str] = set()
    merged = [t for t in list(PRODUCT_TERMS) + v.terms if not (_key(t) in seen or seen.add(_key(t)))]
    if not merged:
        return ""
    terms = "; ".join(merged)
    if en:
        return ("Vocabulary of this account (names and technical terms that may come up; "
                f"spell them exactly like this, understand them like this): {terms}")
    return ("Vokabular dieses Kontos (Namen und Fachbegriffe, die vorkommen können; genau so "
            f"schreiben, so verstehen): {terms}")


def for_room(*accounts: str | None) -> Vocab:
    """Vokabular des ersten bekannten Kontos (Zahler, sonst Ersteller). Fehler -> leer,
    der Call läuft wie ohne Vokabular. Log nur Anzahlen."""
    acc = next((a for a in accounts if a), None)
    if acc is None:
        return Vocab()
    try:
        pruned = prune_auto(acc)
        if pruned:
            logger.info("[vocab] auto pruned=%d", pruned)
    except Exception as e:  # noqa: BLE001  (Aufräumen nie ein Grund, ohne Vokabular zu starten)
        logger.warning("[vocab] prune failed: %s", type(e).__name__)
    try:
        v = load(acc)
    except Exception as e:  # noqa: BLE001
        logger.warning("[vocab] load failed: %s", type(e).__name__)
        return Vocab()
    logger.info("[vocab] loaded terms=%d fixes=%d", len(v.terms), len(v.fixes))
    return v


# ----- Automatisches Vokabel-Wachstum (Produktentscheidung 26.10.2026) ------------------------
_COMMON_DE_EN = frozenset(["a", "ab", "aber", "ach", "achso", "acht", "ago", "ah", "ahh", "aha", "al", "alle", "allem", "allen", "alles", "als", "also", "am", "an", "and", "any", "are", "as", "at", "auch", "auf", "aus", "außer", "be", "bei", "bin", "bis", "bitte", "by", "da", "dabei", "dadurch", "damit", "dann", "dar", "das", "dass", "davon", "dazu", "de", "dem", "den", "denn", "der", "des", "die", "dies", "dieser", "diesem", "diesem", "diesen", "dieser", "dieses", "du", "durch", "ein", "eine", "einem", "einen", "einer", "eines", "er", "es", "etwa", "etwas", "for", "from", "für", "gab", "geben", "gegen", "geht", "gibt", "gibt", "good", "great", "haben", "hab", "habe", "had", "has", "hat", "hatte", "have", "he", "hello", "her", "hier", "him", "his", "how", "i", "ich", "ihn", "ihm", "ihr", "im", "in", "ist", "it", "its", "ja", "je", "jedoch", "jetzt", "kann", "klar", "kommt", "lassen", "macht", "man", "manche", "mehr", "mein", "meine", "no", "noch", "now", "nun", "nur", "ob", "oder", "of", "okay", "on", "one", "or", "out", "own", "per", "please", "right", "schon", "sein", "seine", "sicher", "sie", "sind", "so", "solche", "some", "sollen", "soll", "some", "sorry", "still", "take", "that", "the", "their", "them", "then", "there", "they", "this", "through", "um", "und", "up", "uns", "unser", "was", "wenn", "wer", "werden", "wie", "will", "wir", "with", "wo", "you", "your", "zum", "zur", "zwischen", "bereich", "bitte", "danke", "danke", "dabei", "datum", "datei", "daten", "direkt", "einzel", "email", "erste", "folgt", "grund", "heute", "import", "kommt", "laufe", "liste", "mittel", "model", "monat", "modul", "nach", "neuen", "nicht", "nutzer", "order", "phase", "punkt", "recht", "seite", "service", "stand", "start", "staat", "stelle", "takt", "thema", "token", "typen", "unter", "update", "usern", "varco", "video", "voll", "weise", "weite", "werte", "wilde", "woche", "zeile", "zelle", "zuletzt", "action", "button", "change", "close", "config", "data", "error", "event", "field", "filter", "first", "form", "function", "group", "handler", "header", "input", "label", "level", "limit", "model", "name", "order", "part", "point", "project", "query", "response", "result", "route", "schema", "server", "source", "state", "status", "style", "table", "task", "token", "type", "user", "value", "version", "prozess", "system", "methode", "klasse", "objekt", "parameter", "variable", "funktion", "eigenschaft", "attribut", "bedingung", "ausnahme", "schleife", "array", "index", "stelle", "produkt", "ergebnis", "rechnung", "kunde", "kunden", "konto", "konten", "kosten", "preis", "angebot", "gmbh", "ag", "ug", "ltd", "inc", "corp", "llc", "plc", "sarl", "bv", "nv", "oy", "ab", "spa", "srl", "workflow", "version", "hintergrund", "sprache", "transkription", "abend", "termin", "nachricht", "datei", "projekt", "anbieter", "beispiel", "frage", "antwort", "schritt", "stand", "fehler", "lauf", "zeit", "woche", "monat", "grund", "teil", "thema", "firma", "unternehmen", "karte", "board", "nummer", "link", "seite", "text", "modell", "server", "release", "aufgabe", "bericht", "meldung", "hinweis", "punkt", "liste", "wert", "daten", "dienst", "mail", "telefon", "name", "adresse", "ende", "anfang", "mensch", "team", "gespräch", "anruf", "stimme", "gesprach", "benutzer", "nutzer", "admin", "recht", "service", "status", "update", "release", "system", "nummer", "art", "form", "klasse", "art", "weg", "mitarbeiter", "mitglied", "raum", "kanal", "nachricht", "inhalt", "titel", "beschreibung", "typ", "wahl", "option", "einstellung", "vorgang", "ablauf", "auftrag", "aktion", "schritt", "zeichen", "menge", "art", "prüfung", "pruefung", "einheit", "feld", "gruppe", "reihe", "spalte", "zeile", "block", "sektion", "teil", "abschnitt", "absatz", "bereich", "ebene", "stufe", "schicht", "zustand", "bedingung", "regel", "grenze", "limit", "maximum", "minimum", "standard", "default", "schnittstelle", "verbindung", "verbindung", "quelle", "ziel", "herkunft", "zielort", "pfad", "datei", "ordner", "verzeichnis", "bereich", "umgebung", "plattform", "bereich", "netzwerk", "protokoll", "format", "struktur", "objekt", "instanz", "klasse", "typ", "interface", "event", "ausgabe", "eingabe", "bericht", "zusammenfassung", "übersicht", "uebersicht", "vorlage", "muster", "code", "skript", "befehl", "ausdruck", "funktion", "klasse", "modul", "paket", "bibliothek", "framework", "tool", "werkzeug", "plugin", "erweiterung", "konfiguration", "einstellung", "parameter", "argument", "option", "wert", "schlüssel", "schluessel", "bezeichner", "name", "kennung", "referenz", "adresse", "zeiger", "objekt", "element", "knoten"])

_WORD_RE = re.compile(r"[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß0-9]*(?:[A-Z0-9][A-Za-zÄÖÜäöüß0-9]*)+")
_UPPER_MID_RE = re.compile(r"(?<=[a-zäöüß])[A-Z]")


def mine_terms(text: str) -> list[str]:
    """Markentypische Begriffe aus agent-geschriebenem Text.

    Trifft: CamelCase/BinnenGrossschreibung (FlowDesk), Allkaps-Akronyme (CRM). Keine externen Libs.
    Nie bloß großgeschriebene Wörter (Live-Bug 27.10., drift-swift-ivory-9B93): auf Deutsch ist
    jedes Substantiv und jeder Satzanfang groß, die Regel ">= 5 Zeichen, TitleCase" trug Familie,
    Gesundheit, Menschen, Warte als Deepgram-Keyterms ein und zog die Erkennung zu ihnen hin.
    Namen wie Mondal kommen über Korrekturen bzw. den Operator-Weg (add), nicht hierüber.
    """
    candidates: list[str] = []
    for token in re.split(r"[\s,.:;!?()\[\]{}/\\|\"'`<>&@#%^*=+~]+", text):
        t = token.strip()
        if not t or len(t) > TERM_MAX or len(t) < 2:
            continue
        k = _key(t)
        if k in _COMMON_DE_EN:
            continue
        # CamelCase / BinnenGrossschreibung: mehrere Grossbuchstaben-Übergänge
        if _WORD_RE.fullmatch(t) or _UPPER_MID_RE.search(t):
            candidates.append(t)
            continue
        # Allkaps-Akronyme (CRM, API)
        if t.isupper() and len(t) >= 2 and t.isalpha():
            candidates.append(t)
            continue
    seen: set[str] = set()
    out: list[str] = []
    for c in candidates:
        k = _key(c)
        if k not in seen:
            seen.add(k)
            out.append(c)
    return out


def _non_auto(conn, account_id: str, cur: Vocab) -> int:  # noqa: ANN001
    """Anzahl nicht-auto-Begriffe vorn in der Liste: Summe aller account/operator-Audit-Einträge
    (Sicherheitsnetz: nie mehr als len(terms))."""
    row = conn.execute(
        "SELECT COALESCE(SUM(terms_added), 0) FROM vocab_audit"
        " WHERE account_id = ? AND source IN ('account', 'operator')",
        (account_id,)).fetchone()
    return min(int(row[0]) if row else 0, len(cur.terms))


def prune_auto(account_id: str) -> int:
    """Auto-Begriffe entfernen, die mine_terms heute nicht mehr liefert (Altlast der TitleCase-Regel,
    27.10.). Manuelle/Operator-Begriffe und Korrekturen bleiben. -> Anzahl entfernter Begriffe."""
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = _read(conn, account_id)
            n = _non_auto(conn, account_id, cur)
            auto = cur.terms[n:]
            keep = [t for t in auto if mine_terms(t) == [t]]
            if len(keep) == len(auto):
                conn.execute("COMMIT")
                return 0
            _write(conn, account_id, Vocab(cur.terms[:n] + keep, list(cur.fixes)))
            _audit(conn, account_id, "auto", removed=len(auto) - len(keep))
            conn.execute("COMMIT")
            return len(auto) - len(keep)
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def add_auto(account_id: str, text: str, *, room: str | None = None) -> None:
    """Aus agent-geschriebenem Text mine_terms() holen und best-effort eintragen.

    Schalter VOICEHOOK_VOCAB_AUTOGROW (default AN; 0/false/off = no-op).
    Deckel: max DG_MAX_TERMS Auto-Begriffe; Überlauf verdrängt ältesten AUTO-Begriff,
    manuelle/account/operator-Begriffe werden NIE verdrängt.

    Konvention: nicht-auto-Begriffe stehen immer vor auto-Begriffen in der Liste
    (die Liste ist append-only; add() hängt ans Ende, add_auto() verwaltet nur
    den auto-Abschnitt am Ende). non_auto_count = Summe aus account/operator-Audits.
    """
    if os.environ.get("VOICEHOOK_VOCAB_AUTOGROW", "1").strip().lower() in ("0", "false", "off"):
        return
    new_terms = mine_terms(text)
    if not new_terms:
        return
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            cur = _read(conn, account_id)
            existing_keys = {_key(t) for t in cur.terms}
            to_add = [t for t in new_terms if _key(t) not in existing_keys]
            if not to_add:
                conn.execute("COMMIT")
                return
            non_auto_count = _non_auto(conn, account_id, cur)
            auto_slots = max(0, DG_MAX_TERMS - non_auto_count)

            # Auto-Abschnitt: alles nach den nicht-auto-Begriffen
            manual_terms = list(cur.terms[:non_auto_count])
            current_auto = list(cur.terms[non_auto_count:])
            combined = current_auto + to_add

            # Auf auto_slots kürzen: älteste (vorne) rauswerfen
            if len(combined) > auto_slots:
                combined = combined[len(combined) - auto_slots:]

            new_terms_list = manual_terms + combined
            if new_terms_list == list(cur.terms):
                conn.execute("COMMIT")
                return
            truly_added = max(0, len(combined) - len(current_auto))
            new_vocab = Vocab(new_terms_list, list(cur.fixes))
            _write(conn, account_id, new_vocab)
            _audit(conn, account_id, "auto", room=room, terms=truly_added)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    except Exception:  # noqa: BLE001
        pass
    finally:
        conn.close()


def _levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            curr.append(min(prev[j] + 1, curr[j - 1] + 1,
                            prev[j - 1] + (0 if ca == cb else 1)))
        prev = curr
    return prev[-1]


def derive_fixes(stt_tokens: list[str], keyterms: list[str]) -> list[tuple[str, str]]:
    """Für jeden Keyterm: wenn ein STT-Token nah dran ist (Levenshtein <= 2 ODER <= 20%
    der Länge, nicht identisch, beide > 3 Zeichen), schlage fix (token->keyterm) vor."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for kt in keyterms:
        if len(kt) <= 3:
            continue
        kt_lower = kt.casefold()
        for tok in stt_tokens:
            if len(tok) <= 3:
                continue
            tok_lower = tok.casefold()
            if tok_lower == kt_lower:
                continue
            dist = _levenshtein(tok_lower, kt_lower)
            threshold = max(2, math.floor(len(kt) * 0.2))
            if dist <= threshold:
                pair_key = tok_lower
                if pair_key not in seen:
                    seen.add(pair_key)
                    out.append((tok, kt))
    return out


# ----- API ------------------------------------------------------------------------
def _limits() -> dict:
    return {"max_terms": MAX_TERMS, "max_fixes": MAX_FIXES, "term_max": TERM_MAX,
            "stt_keyterms": DG_MAX_TERMS}


def _out(v: Vocab) -> dict:
    return {"terms": v.terms, "fixes": [{"wrong": w, "right": r} for w, r in v.fixes],
            "limits": _limits()}


def _parse(data: Any) -> tuple[list[str], list[tuple[str, str]]]:
    if not isinstance(data, dict):
        raise VocabError("object expected")
    raw_t = data.get("terms", [])
    raw_f = data.get("fixes", [])
    if not isinstance(raw_t, list) or not isinstance(raw_f, list):
        raise VocabError("terms/fixes: list expected")
    if len(raw_t) > MAX_TERMS or len(raw_f) > MAX_FIXES:
        raise VocabError("too many entries")
    terms = [clean_term(t) for t in raw_t]
    fixes: list[tuple[str, str]] = []
    for f in raw_f:
        if not isinstance(f, dict):
            raise VocabError("fix: object expected")
        w, r = clean_term(f.get("wrong")), clean_term(f.get("right"))
        if _key(w) == _key(r):
            raise VocabError("fix: wrong equals right")
        fixes.append((w, r))
    return terms, fixes


@router.get("/api/me/vocab")
def api_my_vocab(request: Request) -> dict:
    """Eigenes Vokabular des angemeldeten Kontos. Gast: 401."""
    from . import style_routes

    acc = style_routes._require_account(request)
    if not style_routes._rate_ok("vocab:" + acc, style_routes.ME_LIMIT, style_routes.ME_WINDOW):
        raise HTTPException(status_code=429, detail="rate_limited")
    return _out(load(acc))


@router.post("/api/me/vocab")
async def api_add_vocab(request: Request) -> dict:
    """Begriffe/Korrekturen hinzufügen (nie löschen, Doppelte ignoriert)."""
    from . import style_routes

    acc = style_routes._require_account(request)
    if not style_routes._rate_ok("vocab:" + acc, style_routes.ME_LIMIT, style_routes.ME_WINDOW):
        raise HTTPException(status_code=429, detail="rate_limited")
    data = await style_routes._json_body(request, MAX_BODY)
    try:
        terms, fixes = _parse(data)
        v, add_t, add_f = add(acc, terms, fixes)
    except VocabError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    reloaded = await asyncio.to_thread(notify_account, acc) if (add_t or add_f) else 0
    logger.info("[vocab] added terms=%d fixes=%d total=%d/%d reload=%d", add_t, add_f,
                len(v.terms), len(v.fixes), reloaded)
    return {**_out(v), "added": {"terms": add_t, "fixes": add_f}, "reloaded": reloaded}


def _parse_delete(data: Any) -> tuple[list[str], list[str]]:
    if not isinstance(data, dict):
        raise VocabError("object expected")
    raw_t, raw_f = data.get("terms", []), data.get("fixes", [])
    if not isinstance(raw_t, list) or not isinstance(raw_f, list):
        raise VocabError("terms/fixes: list expected")
    if len(raw_t) > MAX_TERMS or len(raw_f) > MAX_FIXES:
        raise VocabError("too many entries")
    return [clean_term(t) for t in raw_t], [clean_term(w) for w in raw_f]


@router.post("/api/me/vocab/delete")
async def api_delete_vocab(request: Request) -> dict:
    """Eigene Begriffe/Korrekturen löschen (Kontoseite). fixes = Liste der Fehlhörungen."""
    from . import style_routes

    acc = style_routes._require_account(request)
    if not style_routes._rate_ok("vocab:" + acc, style_routes.ME_LIMIT, style_routes.ME_WINDOW):
        raise HTTPException(status_code=429, detail="rate_limited")
    data = await style_routes._json_body(request, MAX_BODY)
    try:
        terms, wrongs = _parse_delete(data)
    except VocabError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    v, gone = remove(acc, terms, wrongs)
    reloaded = await asyncio.to_thread(notify_account, acc) if gone else 0
    logger.info("[vocab] removed=%d total=%d/%d reload=%d", gone, len(v.terms), len(v.fixes), reloaded)
    return {**_out(v), "removed": gone, "reloaded": reloaded}


# ----- Operator-Agent eines Calls (Produktentscheidung 19.10.2026) -----------------------------
OP_BATCH = 20                  # Einträge (Begriffe + Korrekturen) je Anfrage
OP_PER_ROOM = 100              # Einträge je Call insgesamt (vocab_audit)
OP_LIMIT, OP_WINDOW = 10, 600  # Anfragen je Call in 10 Minuten
TOPIC_RELOAD = "vh.vocab"      # Server -> Worker: Vokabular neu aus der DB lesen (Paket leer)


async def _operator(tok: str) -> tuple[str, str, str]:
    """(Raum, Identität, Label) des Operators zum Bearer: Bridge-/MCP-Session, LiveKit-Token
    eines direkt verbundenen Operators (vh.role agent) oder Pump-Token seines Helfer-Hubs.
    401/404/403/410."""
    import os

    from . import bridge, bridge_routes, helper_hub
    from .tokens import verify_livekit_token

    if not tok:
        raise HTTPException(status_code=401, detail="missing Authorization: Bearer <session>")
    if bridge.REGISTRY.get(tok) is not None:
        s = bridge_routes._live(await bridge_routes.resolve_session(tok))
        room, ident, label = s.room_name, s.identity, s.label or ""
    elif (claims := verify_livekit_token(tok, api_key=os.environ.get("LIVEKIT_API_KEY", ""),
                                         api_secret=os.environ.get("LIVEKIT_API_SECRET", ""))) is not None:
        attrs = claims.get("attributes") if isinstance(claims.get("attributes"), dict) else {}
        room = str((claims.get("video") or {}).get("room") or "")
        ident = str(claims.get("sub") or "")
        label = str(attrs.get("vh.name") or "")
        if attrs.get("vh.role") != "agent" or not room or not ident:
            raise HTTPException(status_code=403, detail="not an operator token")
    elif (hub := helper_hub.HUBS.by_pump(tok)) is not None:
        # CLI-WebRTC nach Ablauf ihres LiveKit-Tokens (1 h): Pump-Token des Helfer-Hubs,
        # wie /api/cli/notify_me und /api/card/image (Call 20.10.: 404 nach >1 h Join)
        if hub.ended:
            raise HTTPException(status_code=410, detail="call has ended")
        room, ident, label = hub.room_name, hub.identity, ""
    else:
        raise HTTPException(status_code=404, detail="unknown or expired session")
    if helper_hub._room_ended(room):
        raise HTTPException(status_code=410, detail="call has ended")
    return room, ident, label


def account_rooms(account_id: str) -> list[str]:
    """Räume, deren Worker das Vokabular dieses Kontos lädt (room_payer == Konto) und die
    nicht beendet sind: aktive Wallet-Bindungen und angemeldet erstellte Räume (free_rooms,
    dort höchstens freetier._KEEP_DAYS alt). Ob dort gerade ein Call läuft, prüft _lk_live."""
    import time

    from . import freetier

    cands: list[str] = []
    conn = db.connect()
    try:
        cands += [r[0] for r in conn.execute(
            "SELECT room FROM room_wallets WHERE account_id = ? AND closed_at IS NULL"
            " AND expires_at > ?", (account_id, time.time()))]
    finally:
        conn.close()
    conn = freetier.connect()
    try:
        cands += [r[0] for r in conn.execute(
            "SELECT room FROM free_rooms WHERE account = ? AND room NOT IN"
            " (SELECT room FROM ended_rooms)", (account_id,))]
    finally:
        conn.close()
    out: list[str] = []
    for room in dict.fromkeys(cands):
        if room_payer(room) == account_id:
            out.append(room)
    return out


def _lk_live(rooms: list[str]) -> set[str]:
    """Davon die Räume, die in LiveKit gerade existieren (ein ListRooms-Aufruf, Box-lokal).
    Fehler -> leer (dann gilt die Änderung ab dem nächsten Call, wie bisher)."""
    import os
    import urllib.error
    import urllib.request

    from . import abnahme_role
    from . import server as srv

    # Die Raumliste kommt aus der Datenbank. In der Abnahme ist das die KOPIE mit echten, vielleicht gerade
    # laufenden Räumen (Review #1077): jede Seite spricht nur ihre eigenen an, sonst endete der Aufruf
    # dort an der Zugangs-Sperre als 500.
    rooms = abnahme_role.own_rooms(list(rooms))
    api_key, api_secret = os.environ.get("LIVEKIT_API_KEY", ""), os.environ.get("LIVEKIT_API_SECRET", "")
    if not rooms or not api_key or not api_secret:
        return set()
    req = urllib.request.Request(
        f"{srv._lk_http_url()}/twirp/livekit.RoomService/ListRooms", method="POST",
        data=json.dumps({"names": list(rooms)}).encode(),
        headers={"Authorization": f"Bearer {srv._lk_admin_jwt(api_key, api_secret, '', list_rooms=True)}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=3) as f:
            listed = json.loads(f.read() or b"{}").get("rooms") or []
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        logger.warning("[vocab] list rooms: %s", type(e).__name__)
        return set()
    want = set(rooms)
    return {r.get("name") for r in listed if isinstance(r, dict) and r.get("name") in want}


def notify_account(account_id: str) -> int:
    """Kontoseite hat das Vokabular geändert: Worker aller laufenden Calls dieses Kontos
    anstoßen (Bug 22.10.: vorher erst ab dem nächsten Call). -> Anzahl angestoßen."""
    try:
        live = _lk_live(account_rooms(account_id))
    except Exception as e:  # noqa: BLE001  gespeichert ist es trotzdem
        logger.warning("[vocab] account rooms: %s", type(e).__name__)
        return 0
    return sum(1 for room in sorted(live) if notify_room(room))


def notify_room(room: str) -> bool:
    """Worker des Raums anstoßen (LiveKit SendData vom Server, nur an Teilnehmer kind AGENT,
    Inhalt leer: der Worker liest das Vokabular selbst aus der DB). True = zugestellt."""
    import base64
    import os
    import urllib.error
    import urllib.request

    from . import abnahme_role
    from . import server as srv

    if not abnahme_role.own_rooms([room]):   # Raum der anderen Seite (Abnahme gegen echt): nie ansprechen
        return False
    parts = srv._lk_participants(room)
    idents = [p.get("identity") for p in parts or [] if p.get("kind") in (4, "AGENT") and p.get("identity")]
    if not idents:
        return False
    api_key, api_secret = os.environ.get("LIVEKIT_API_KEY", ""), os.environ.get("LIVEKIT_API_SECRET", "")
    body = {"room": room, "data": base64.b64encode(b"{}").decode("ascii"), "kind": "RELIABLE",
            "topic": TOPIC_RELOAD, "destination_identities": idents}
    req = urllib.request.Request(
        f"{srv._lk_http_url()}/twirp/livekit.RoomService/SendData", method="POST",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {srv._lk_admin_jwt(api_key, api_secret, room)}",
                 "Content-Type": "application/json"})
    try:
        urllib.request.urlopen(req, timeout=3).read()
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        logger.warning("[vocab] notify room=%s: %s", room, type(e).__name__)
        return False
    return True


@router.post("/api/bridge/vocab")
async def api_operator_vocab(request: Request) -> dict:
    """Operator-Agent fügt dem Konto des Zahlers dieses Calls Vokabular hinzu (nie löschen,
    nie lesen). Body wie POST /api/me/vocab, höchstens OP_BATCH Einträge."""
    from . import bridge_routes, style_routes

    room, ident, label = await _operator(bridge_routes._bearer(request))
    return await operator_add(room, ident, label, await style_routes._json_body(request, 16_000))


async def operator_add(room: str, ident: str, label: str, data: Any) -> dict:
    """Kern für REST (/api/bridge/vocab) und MCP (add_vocab): prüfen, Zahler finden, hinzufügen,
    Audit, Worker anstoßen. Antwort nur Anzahlen."""
    from . import style_routes

    try:
        terms, fixes = _parse(data)
        if not terms and not fixes:
            raise VocabError("terms or fixes required")
        if len(terms) + len(fixes) > OP_BATCH:
            raise VocabError(f"too many entries (max {OP_BATCH} per request)")
    except VocabError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    if not style_routes._rate_ok("vocab-op:" + room, OP_LIMIT, OP_WINDOW):
        raise HTTPException(status_code=429, detail="rate_limited")
    acc = await asyncio.to_thread(room_payer, room)
    if acc is None:
        raise HTTPException(status_code=409, detail=(
            "this call has no account (guest call): vocabulary needs a logged-in payer"))
    used = await asyncio.to_thread(room_added, room)
    if used + len(terms) + len(fixes) > OP_PER_ROOM:
        raise HTTPException(status_code=429, detail=(
            f"vocabulary limit of this call reached ({used}/{OP_PER_ROOM} entries)"))
    try:
        v, add_t, add_f = await asyncio.to_thread(add, acc, terms, fixes, source="operator",
                                                  room=room, actor=ident)
    except VocabError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    reloaded = bool(add_t or add_f) and await asyncio.to_thread(notify_room, room)
    logger.info("[vocab] operator add room=%s op=%s label=%s terms=%d fixes=%d reload=%s",
                room, ident, label or "-", add_t, add_f, reloaded)
    return {"ok": True, "added": {"terms": add_t, "fixes": add_f},
            "total": {"terms": len(v.terms), "fixes": len(v.fixes)},
            "call_left": max(0, OP_PER_ROOM - used - add_t - add_f), "reloaded": reloaded}
