"""Anonyme Tageszahlen: welche UTM-Quellen bringen Besucher, Calls und Aufladungen (nur Admin).

GET /api/admin/funnel?day=YYYY-MM-DD   (Default: gestern, UTC)
Auth wie /api/admin/free-pot: ohne VOICEHOOK_LIVE_KEY 404, sonst Bearer-Header mit
constant-time-Vergleich (401). Der Schlüssel steht nie in der URL.

Abruf von devbox:
    curl -sS -H "Authorization: Bearer $KEY" \\
      "https://voicehook.ai/api/admin/funnel?day=$(date -u -d yesterday +%F)"

Kein Client-JS, keine Cookies, kein Tracking-Dienst. Quellen, alle nur lesend:
- Caddy-Access-Log (VOICEHOOK_CADDY_LOG, Default /var/log/caddy/access.log) plus rotierte
  Dateien daneben (access-*.log, access-*.log.gz). Zeilenformat `format console`: Präfix
  (Zeit, Level, Logger, Nachricht, Tabs, ANSI-Farben) + JSON. Gestreamt, Zeile für Zeile;
  JSON wird nur für Zeilen geparst, deren Präfix-Datum in Frage kommt (Tag +-1, für die
  Zeitzone des Präfixes), maßgeblich ist danach `ts` (UTC). Dateien, die vor Tagesbeginn
  zuletzt geschrieben wurden, werden übersprungen.
- $VOICEHOOK_STATE_DIR/freetier.sqlite und billing.sqlite, geöffnet mit
  `file:...?mode=ro` (uri=True). Keine Schemaänderung, kein Schreiben. Bei WAL-Datenbanken
  legt SQLite auch lesend die üblichen Begleitdateien -shm/-wal an, falls sie gerade fehlen
  (gemeinsamer Lese-Index, keine Datenänderung; die nächste schreibende Verbindung räumt sie ab).

Zählregeln
- landing: GET, Status 200, Pfad genau "/" (mit oder ohne Query). Zählregel landing_rule je
  Tag: "home-v2" (seit PR B, Karte XXXXXXXX) unterscheidet sich von "home-v1" (Tagesdateien
  ohne das Feld) nur darin, dass srsltid und gad_source (Google) als Besuchs-Schlüssel gelten
  statt als Probe; Pfad, Quellen und Ausschlüsse sind gleich. Summen über mehrere Tage tragen
  landing_rules (alle Regeln im Fenster), damit gemischte Summen sichtbar sind. utm_campaign aus der
  Query, kleingeschrieben; nur [a-z0-9._-], 1 bis 40 Zeichen, sonst "other". utm_source
  über norm_source (Quellen-Tags, Produktentscheidung 10.10.): kleingeschrieben, "_"/Leerzeichen -> "-",
  Aliase (x.com/twitter -> x, gh -> github, ...), dann nur bekannte Quellen (KNOWN_SOURCES
  plus VH_FUNNEL_SOURCES) und die Familien linkedin-*, presse-*, awesome-*, reddit-*; alles andere "other".
  Ohne utm_source: "direct" (Kampagne dann ""), ohne utm_campaign: "".
  landing_direct_referrers (20.10.): für die direct-Landings nur der Host des Referer-Headers
  (kleingeschrieben, ohne Port, ohne führendes "www."), Host -> Anzahl; ohne Referrer
  "(none)", unlesbarer Host "(invalid)". Pfad und Query des Referrers werden nie gelesen
  oder ausgegeben. Aufrufe mit eigener Domain als Referrer (voicehook.ai und
  Subdomains, interne Navigation zurück auf "/", seit 24.11. auch mit UTM in der Adresse)
  sind keine Landing: sie zählen nur als views_excluded_self_nav. Kurzlinks /go/<code> (golinks.py) leiten auf "/" mit UTM um und zählen
  damit als normale Kampagnen-Landing.
  home_from_subpage_referrer (PR B): von diesen self_nav-Aufrufen die, deren Referer-PFAD
  eine Unterseite der Hauptdomain ist, je Seitengruppe (Übergang Unterseite -> Startseite).
  Der Pfad wird nur dafür im Speicher gelesen, nie gespeichert oder ausgegeben. Eine
  Mitnahme der Quelle von der Unterseite gibt es bewusst nicht (Team 25.11.: erst bauen,
  wenn dieser Zähler über 14 Tage echte Übergänge zeigt; 19.-24.11.: 0).
- page_views (PR B): Abrufe öffentlicher Unterseiten, getrennt vom Trichter (nie landing).
  Gruppen PAGE_GROUPS (guides, docs, setup, legal; Pfad wird nie ausgegeben). /mcp ist keine
  Seite (MCP-Endpunkt). Gleiche Ausschlüsse wie landing (GET 200, Proben, intern, Bots,
  eigener Referer), gezählt nur in page_views_excluded. page_views: Zeilen je Gruppe,
  Quelle, Kampagne, Referrer-Host und UA-Klasse (ua_class: browser, agent, other; nur im
  Speicher aus dem UA abgeleitet). page_views_by_group zählt nur ua_class browser. Je Tag
  höchstens PV_HOSTS_MAX Referrer-Hosts und ebenso viele Kampagnen einzeln, der Rest als
  "(weitere)", Anzahl in page_views_hosts_folded / page_views_campaigns_folded (nichts still
  verworfen, admin-funnel.js zeigt beide).
  Interne Links aus Call-Oberfläche und Konto (linkify.js, voice.html, kanban.js,
  decisions.js, konto-board.js) schicken für eigene Seiten rel=noopener mit
  referrerPolicy=origin (nur der Origin, nie Raumpfad oder Einladung), damit ein Klick auf
  eine Unterseite als interne Navigation (self_nav) zählt statt als direct-Aufruf.
  Bots (User-Agent leer oder passt auf _BOT_RE, u. a. Link-Vorschauen von LinkedIn,
  Slack, WhatsApp) zählen nicht, nur ihre Anzahl: bot_views_excluded. Scanner-Proben auf
  "/" mit fremden Query-Schlüsseln (z. B. ?rest_route=) zählen ebenfalls nicht:
  probe_views_excluded. Der User-Agent wird nur im Speicher geprüft, nie ausgegeben.
  Interne Aufrufe (views_excluded_internal, Produktentscheidung 10.10.): Browser mit dem Cookie
  vh_int=1 zählen nicht. Das Cookie setzt nur der geheime Link GET /api/internal-mark
  (unten); Besucher bekommen es nie. Caddy loggt Cookies nicht; für so einen Browser setzt
  Caddy den Antwort-Header X-Vh-Internal: 1 (infra/caddy/Caddyfile.tmpl), der im Log
  steht und vom Client nicht vorgetäuscht werden kann. Keine IP wird dafür gespeichert
  oder verglichen. Headless-Browser (unsere E2E- und Live-Checks, User-Agent "Headless")
  zählen ebenfalls als intern, nicht als Bot. Inhabers Browser markiert sich selbst: meldet
  /api/me exempt=true, ruft die Seite einmal POST /api/internal-mark/self (setzt dasselbe
  Cookie, nur für Ausnahme-Konten/-Merkmale).
- calls_started: ein Raum, den der Server für einen Call angelegt hat (billing_routes.
  register_new_room). Dort gilt: Gratis-Start -> Zeile in freetier.free_rooms; Start mit
  Guthaben -> Zeile in billing.room_wallets. Hat jemand Gratis-Rest UND Guthaben, steht
  der Raum in beiden (der Worker bucht erst gratis, dann vom Guthaben).
    free   = free_rooms des Tages mit exempt=0 (Gratis-Start, ggf. danach Guthaben)
    wallet = room_wallets des Tages, deren Raum nicht schon unter free zählt (reiner
             Guthaben-Start)
    total  = free + wallet (jeder Raum genau einmal)
  Nicht gezählt (calls_excluded_internal): exempt=1 (Admin-Live-Raum, Operator-Räume
  von call-starten) sowie Räume von Ausnahme-Merkmalen/-Konten (VH_FREE_EXEMPT_KEYS,
  VH_FREE_EXEMPT_ACCOUNTS), also Inhabers eigene Tests, plus die Calls des Review-Raums
  (review.sqlite review_usage.calls des Tages; der Raum steht nie in free_rooms/room_wallets).
  free_rooms hält nur 7 Tage (freetier._KEEP_DAYS): für ältere Tage sind free und
  total null und calls_complete false.
- csp_reports: Tageszähler aus csp_report (Summe, Anzahl Schlüssel, Top 20 nach Anzahl;
  nur directive, blocked-Origin, Pfad, disposition). Für zwischengespeicherte Tage ohne
  das Feld wird es beim Lesen ergänzt (die Zähler liegen in $VOICEHOOK_STATE_DIR/csp/).
- topups: stripe_sessions mit processed_at am Tag (gutgeschriebene Aufladungen), Anzahl
  und Summe in EUR. Spätere Rückbuchungen (reversals) sind nicht abgezogen.
- accounts_created: am Tag angelegte Konten (accounts.created_at), auch ohne Raum; ohne interne Konten
  und ohne die Test-Domain .invalid. checkouts: am Tag begonnene Bezahlvorgänge (checkout_sessions),
  davon abgeschlossen (in stripe_sessions), und die Summe der nicht abgeschlossenen in EUR. Beide null,
  wenn die Tabelle fehlt. Tage aus dem Zwischenspeicher von vor dem 08.12.2026 haben die Felder nicht.
  checkouts.accounts / accounts_open: Konten mit mindestens einem Vorgang bzw. ohne einen abgeschlossenen.
  Andere Zählbasis als topups: checkouts zählt nach dem Tag des BEGINNS und ohne interne Konten, topups
  nach dem Tag der Zahlung über alle Konten; die beiden Zahlen müssen nicht gleich sein.

Anonymität: Ausgabe und Datei enthalten nur Zählwerte und normierte UTM-Werte. Keine
IP, kein User-Agent, keine Raumnamen, keine Invite-Codes, keine Konto-IDs. Verknüpft
wird nichts (Aufrufe und Calls sind getrennte Summen, kein Join über IP oder Cookie).
Rohlogs werden weder verändert noch kopiert.

Cache: abgeschlossene Tage (< heute UTC) werden einmal berechnet und als
$VOICEHOOK_STATE_DIR/funnel/YYYY-MM-DD.json abgelegt (atomar, 0640), danach aus der Datei
geliefert. Der heutige Tag wird live berechnet und nie gespeichert. Zukunft oder
ungültiges Datum: 400.

Aufbewahrung der Tageszähler (Inhaber/dev2 10.10., Datenschutzerklärung): die Tagesdateien
enthalten nur Summen ohne Personenbezug und werden KEEP_MONTHS (25) Monate gehalten; ältere
löscht purge_cache() höchstens einmal je Tag und Prozess (angestoßen beim Ablegen eines
Tages). Raum-Etiketten: funnel_store (35 Tage).

Geräteklasse (21.10., Handy-These): by_device = {Stufe: {mobile, desktop, unknown}} für
landing, call_started, setup_copied, invite_copied, agent_joined, call_1min_agent und
topup_count. Abgeleitet NUR aus dem User-Agent (device_class), nie aus der IP; der User-Agent
wird nie gespeichert oder ausgegeben. landing: UA des gezählten Aufrufs (Bots, intern, Proben
wie oben schon vorher raus). Raum-Stufen: Geräteklasse des Browsers, der den Raum angelegt hat
(funnel_store.device). create_call legt der Agent an: "unknown". Aufladungen: Geräteklasse des
Raums, dem die Aufladung zugeordnet ist. Räume von vor dem 21.10.: "unknown". iPad meldet sich
seit iPadOS 13 als Mac und zählt daher als desktop. Bestehende Felder bleiben unverändert.

Vor-Raum-Stufen (24.10., Landing-Funnel): pre_stages = {Quelle: {Stufe: Anzahl}} für start,
start_delta (Klick auf Haupt-/Zweit-Einstieg), setup_open (Setup-Text sichtbar), setup_auto
(Text beim Klick kopiert), setup_copy (Kopieren-Knopf). Reine Tageszähler ohne Raum-ID, die
Seite meldet nur Stufe und utm_source (POST /api/funnel/event ohne room).

MCP-Weg (01.12.): mcp_stages = {Aufrufer-Art: {Programmklasse: {Stufe: Anzahl}}}. Aufrufer-Art:
exempt (Agent-Schlüssel eines Ausnahme-Kontos, also wir selbst), key (fremder Agent-Schlüssel),
anon (kein Schlüssel). Stufen: create_call, join_wait (Mensch noch nicht da), join_ok, next, say,
decide. Programmklasse wie die Kampagne von create_call (mcp_server.client_campaign). Reine
Tageszähler der Werkzeugaufrufe über /mcp, keine Räume, keine Konten.

7-Tage-Summe (Teil 4): stages_7d = Summe der Matrix Quelle x Stufe über den Tag und die
sechs Tage davor (aus den Tagesdateien bzw. live für heute), days = Anzahl Tage mit Stufen.
Wird bei jeder Antwort neu gebildet, nie in der Tagesdatei gespeichert.
"""

from __future__ import annotations

import contextlib
import gzip
import hmac
import json
import logging
import os
import re
import sqlite3
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, Field

from . import csp_report, freetier

logger = logging.getLogger("voicehook.funnel")
router = APIRouter()

ATTRIBUTION = "none: page views and calls are separate sums; no IP-based joining"
FREE_ROOMS_KEEP_DAYS = 7  # wie freetier._KEEP_DAYS

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_UTM_RE = re.compile(r"^[a-z0-9._-]{1,40}$")
_BOT_RE = re.compile(
    r"bot|crawl|spider|slurp|curl|wget|python|headless|preview|facebookexternalhit|"
    r"linkedinbot|slackbot|slack-imgproxy|whatsapp|telegram|discord|skype|embedly|"
    r"go-http|java/|okhttp|axios|node-fetch|httpx|aiohttp|libwww|scrapy|lighthouse|"
    r"pingdom|uptime|monitor|ahrefs|semrush|bytespider|meta-externalagent|claude-user|"
    r"chatgpt-user|perplexity|google-inspectiontool|feedfetcher|"
    # 09.10.: Scanner, die als Views durchrutschten (sr-malware-detection, Google-Safety,
    # "Hello ..." und ein nackter "Mozilla/5.0" ohne Browser-Angaben)
    r"sr-malware-detection|google-safety|^hello\b|^mozilla/[\d.]+\s*$",
    re.IGNORECASE,
)
# Geräteklasse nur aus dem User-Agent (21.10.). Reihenfolge: mobil vor Desktop, denn Android-UAs
# enthalten "Linux" und iPhone-UAs "like Mac OS X".
DEVICE_KEYS = ("mobile", "desktop", "unknown")
_MOBILE_RE = re.compile(r"iphone|ipod|ipad|android|mobi|windows phone|blackberry|bb10|opera mini|iemobile|kaios",
                        re.IGNORECASE)
_DESKTOP_RE = re.compile(r"windows nt|macintosh|mac os x|x11|linux|cros", re.IGNORECASE)
_ROTATED_RE = re.compile(r"^\.\d{1,2}(\.gz)?$")   # logrotate: .1, .2.gz, …
_HEADLESS_RE = re.compile(r"headless", re.IGNORECASE)  # Playwright/agent-browser: unsere Checks
# Interner Browser: Cookie vh_int=1 -> Caddy setzt den Antwort-Header X-Vh-Internal: 1.
INTERNAL_COOKIE = "vh_int"
INTERNAL_COOKIE_MAX_AGE = 400 * 86400  # Browser-Höchstwert (Chrome kappt bei 400 Tagen)
# Query-Schlüssel, die ein echter Besuch mitbringen kann; alles andere = Probe. srsltid (Google
# Shopping/Suche) und gad_source (Google Ads) seit home-v2.
_LANDING_KEYS = {"fbclid", "gclid", "msclkid", "li_fat_id", "trk", "ref", "lang", "srsltid", "gad_source"}
# Agenten und Bibliotheken, die Seiten abrufen, ohne Bot zu heißen (Zweitprüfung #1008: node,
# undici, Bun, opencode). Zählen in page_views als ua_class "agent", nie in page_views_by_group.
_AGENT_UA_RE = re.compile(
    r"^(node|undici|bun|deno|opencode|claude-code|claude-cli|cursor|codex|gemini-cli|got|ky|"
    r"electron-fetch|reqwest|ruby|php|dart|rust|powershell)\b|\bundici\b|node\.js|\bbun/",
    re.IGNORECASE)


# ----- Auth (wie /api/admin/free-pot) ------------------------------------------

def _live_key_ok(given: str) -> bool:
    """Gleich server._live_key_ok (eigene Kopie: server importiert dieses Modul)."""
    key = os.environ.get("VOICEHOOK_LIVE_KEY", "")
    return bool(key) and bool(given) and hmac.compare_digest(given, key)


def _require_admin(request: Request) -> None:
    if not os.environ.get("VOICEHOOK_LIVE_KEY"):
        raise HTTPException(status_code=404, detail="not found")
    auth = request.headers.get("authorization", "")
    given = auth[7:] if auth.lower().startswith("bearer ") else ""
    if not _live_key_ok(given):
        raise HTTPException(status_code=401, detail="unauthorized")


# ----- Pfade -------------------------------------------------------------------

def _state_dir() -> Path:
    return Path(os.environ.get("VOICEHOOK_STATE_DIR", "/opt/voicehook/state"))


def _log_path() -> Path:
    return Path(os.environ.get("VOICEHOOK_CADDY_LOG", "/var/log/caddy/access.log"))


def _day_bounds(day: date) -> tuple[float, float]:
    start = datetime(day.year, day.month, day.day, tzinfo=UTC).timestamp()
    return start, start + 86400.0


# ----- Landing-Aufrufe aus dem Caddy-Log ---------------------------------------

def _log_files(main: Path, since: float) -> list[Path]:
    """Aktuelles Log + rotierte Dateien, ohne die, die vor `since` zuletzt geschrieben wurden
    (können den Tag nicht enthalten). Rotiert wird zweifach: logrotate (täglich 00:00 UTC,
    #310: access.log.1, access.log.2.gz … access.log.6.gz) und Caddy selbst ab 100 MB
    (access-<zeit>.log[.gz]). Bis 11.10. las der Funnel nur Caddys Kopien: nach dem ersten
    logrotate-Lauf fehlte der Vortag (10.10. mit 0 Aufrufen gespeichert)."""
    files = [main] if main.exists() else []
    files += sorted(main.parent.glob(f"{main.stem}-*{main.suffix}*"))
    files += sorted(p for p in main.parent.glob(f"{main.name}.*") if _ROTATED_RE.match(p.name[len(main.name):]))
    out = []
    for p in files:
        try:
            if p.is_file() and p.stat().st_mtime >= since:
                out.append(p)
        except OSError:
            continue
    return out


def _open_lines(path: Path) -> Iterator[str]:
    opener = gzip.open if path.name.endswith(".gz") else open
    with opener(path, "rt", encoding="utf-8", errors="replace") as f:
        yield from f


# Quellen-Tags (Produktentscheidung 10.10.): feste Liste, damit der Funnel nicht in Schreibweisen zerfällt.
KNOWN_SOURCES = frozenset({
    "create-call", "invite", "agent-join",           # Links aus dem Produkt (create_call, Einladung, Agent-Join)
    "github", "linkedin", "youtube", "x", "newsletter", "reddit", "hackernews", "producthunt",
    "aitmpl",                                        # Plugin-Verzeichnis (Kampagne d4-plugins, 10.10.)
    "mcpso", "mcpregistry",                          # MCP-Verzeichnisse mcp.so, MCP Registry (Dev-Herkunft, #440)
    "desk",                                          # Handy-Weiche: vom Handy geteilter Kurzlink /go/desk
    # 24.11. (ein Agent, ein Agent-Karte XXXXXXXX): Verzeichnisse, KI-Suchen und Agenten-Texte. Messwert: in den
    # 35 Tagesdateien bis 24.11. kamen cursor-plugins (22) und chatgpt.com (2) unter "other" an.
    "cursor-plugins", "glama", "smithery", "pulsemcp", "pypi",   # Verzeichnisse/Registries
    "chatgpt", "perplexity", "claude", "gemini",                 # KI-Suchen und -Assistenten
    "opencode", "cursor",                                        # Agenten-Werkzeuge
    "skill", "llms",                                             # Links aus SKILL.md und llms.txt
    # 28.11. (ein Agent): Claude Code Plugin-Verzeichnis (Homepage-Link im Plugin 1.4.4, Kampagne harness-2611)
    "claude-plugins",
})
# awesome-* (24.11.): GitHub-Listen wie awesome-remote-mcp (12 in 35 Tagen), awesome-vibe-coding (1)
# reddit-* (28.11.): je Subreddit getrennt (reddit-claudeai, reddit-claudecode, reddit-mcp; ein Agent' Beiträge,
# Kampagne harness-2811); "reddit" allein bleibt die bekannte Sammelquelle.
SOURCE_FAMILIES = ("linkedin-", "presse-", "awesome-", "reddit-")  # z. B. linkedin-post, presse-heise
_SOURCE_ALIASES = {
    "x.com": "x", "twitter": "x", "twitter.com": "x", "gh": "github", "github.com": "github",
    "yt": "youtube", "youtube.com": "youtube", "hn": "hackernews", "news.ycombinator.com": "hackernews",
    "ph": "producthunt", "linkedin.com": "linkedin", "lnkd.in": "linkedin",
    "createcall": "create-call", "agentjoin": "agent-join",
    # 24.11.: Hosts, die KI-Suchen selbst als utm_source anhängen (chatgpt.com tut das), exakt verglichen
    "chatgpt.com": "chatgpt", "www.chatgpt.com": "chatgpt", "chat.openai.com": "chatgpt",
    "perplexity.ai": "perplexity", "www.perplexity.ai": "perplexity", "claude.ai": "claude",
    "gemini.google.com": "gemini", "glama.ai": "glama", "smithery.ai": "smithery",
    "pulsemcp.com": "pulsemcp", "www.pulsemcp.com": "pulsemcp", "pypi.org": "pypi",
    "opencode.ai": "opencode", "cursor.com": "cursor", "cursor.directory": "cursor-plugins",
    "llms.txt": "llms", "skill.md": "skill",
}
_FAMILY_RE = re.compile(r"^[a-z0-9.-]{1,30}$")


def _extra_sources() -> frozenset[str]:
    """Zusätzliche bekannte Quellen aus VH_FUNNEL_SOURCES (kommagetrennt), ohne Deploy."""
    raw = os.environ.get("VH_FUNNEL_SOURCES", "")
    return frozenset(v for v in (p.strip().lower() for p in raw.split(",")) if _UTM_RE.match(v))


def _source_slug(value: str | None) -> str:
    v = re.sub(r"[\s_]+", "-", (value or "").strip().lower())
    v = re.sub(r"-{2,}", "-", v).strip("-")
    return _SOURCE_ALIASES.get(v, v)


def norm_source(value: str | None) -> str:
    """utm_source -> Quellen-Tag: bekannte Quelle, Familie (linkedin-*, presse-*, awesome-*, reddit-*) oder "other"."""
    v = _source_slug(value)
    if v in KNOWN_SOURCES or v in _extra_sources():
        return v
    for fam in SOURCE_FAMILIES:
        if v.startswith(fam) and _FAMILY_RE.match(v[len(fam):]):
            return v
    return "other"


def _norm_utm(value: str | None) -> str:
    v = (value or "").strip().lower()
    return v if _UTM_RE.match(v) else "other"


def _user_agent(req: dict) -> str:
    ua = (req.get("headers") or {}).get("User-Agent") or ""
    if isinstance(ua, list):
        ua = ua[0] if ua else ""
    return str(ua)


def device_class(ua: str | None) -> str:
    """User-Agent -> "mobile" | "desktop" | "unknown". Nur Klassifikation im Speicher."""
    ua = ua or ""
    if _MOBILE_RE.search(ua):
        return "mobile"
    if _DESKTOP_RE.search(ua):
        return "desktop"
    return "unknown"


def _device_zero() -> dict[str, int]:
    return dict.fromkeys(DEVICE_KEYS, 0)


_HOST_RE = re.compile(r"^[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63}){0,10}$")
NO_REFERRER = "(none)"
BAD_REFERRER = "(invalid)"
OWN_HOSTS = ("voicehook.ai",)  # interne Navigation, nie eine Landing (Promo 20.10.)


def is_own_host(host: str) -> bool:
    return any(host == h or host.endswith("." + h) for h in OWN_HOSTS)


def referrer_host(req: dict) -> str:
    """Nur der Host des Referer-Headers (nie Pfad/Query): lowercased, ohne Port und "www."."""
    ref = (req.get("headers") or {}).get("Referer") or ""
    if isinstance(ref, list):
        ref = ref[0] if ref else ""
    ref = str(ref).strip()
    if not ref:
        return NO_REFERRER
    try:
        host = urlsplit(ref).hostname or ""
    except ValueError:
        return BAD_REFERRER
    host = host.rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    return host if _HOST_RE.match(host) else BAD_REFERRER


LANDING_RULE = "home-v2"
# Unterseiten nach den Caddy-Routen (infra/caddy/Caddyfile.tmpl: @footer, /docs/mcp, @guides).
# Produktseiten (/r/<raum>, /login, /account, /aufladen, /device, /oauth) und Dateien zählen nie.
PAGE_GROUPS = ("guides", "docs", "setup", "legal")
_GUIDE_RE = re.compile(r"^/(guides|anleitung)/[a-z0-9-]{1,80}$")
# /mcp ist der MCP-Endpunkt, keine Seite. Referrer-Hosts je Tag in page_views: die häufigsten
# PV_HOSTS_MAX einzeln, der Rest sichtbar zusammengefasst als "(weitere)" (page_views_hosts_folded).
PV_HOSTS_MAX = 50
PV_HOSTS_REST = "(weitere)"
_LEGAL_PATHS = frozenset({"/privacy", "/imprint", "/impressum", "/datenschutz"})
UA_CLASSES = ("browser", "agent", "other")


def page_group(path: str) -> str | None:
    """Pfad -> Gruppe einer öffentlichen Unterseite oder None (Startseite, Produkt, Datei).
    Die .html-Form jeder Seite zählt gleich (Caddy liefert sie als Datei aus)."""
    p = path[:-5] if path.endswith(".html") else path
    if _GUIDE_RE.match(p):
        return "guides"
    if p == "/docs/mcp":
        return "docs"
    if p == "/setup":
        return "setup"
    return "legal" if p in _LEGAL_PATHS else None


def ua_class(ua: str) -> str:
    """browser (Mozilla-UA mit Geräteangabe), agent (_AGENT_UA_RE) oder other. Nur im Speicher."""
    if _AGENT_UA_RE.search(ua):
        return "agent"
    if ua.lower().startswith("mozilla/") and device_class(ua) != "unknown":
        return "browser"
    return "other"


def _own_referrer_group(req: dict) -> str | None:
    """Seitengruppe des Referer-Pfads, nur wenn der Referer die Hauptdomain ist, sonst None.
    Der Pfad wird nur hier im Speicher gelesen, nie gespeichert oder ausgegeben
    (home_from_subpage_referrer)."""
    if referrer_host(req) not in OWN_HOSTS:   # nur die Hauptdomain (www. abgeschnitten); Subdomains: self_nav
        return None
    ref = (req.get("headers") or {}).get("Referer") or ""
    if isinstance(ref, list):
        ref = ref[0] if ref else ""
    try:
        return page_group(urlsplit(str(ref).strip()).path or "/")
    except ValueError:
        return None


def _internal(d: dict) -> bool:
    v = (d.get("resp_headers") or {}).get("X-Vh-Internal") or ""
    vals = v if isinstance(v, list) else [v]
    return any(str(x).strip() == "1" for x in vals)


# Suchmaschinen und KI-Crawler nach Kennung im User-Agent (feste Liste, Ausgabe nur der Listenname).
# Reihenfolge zählt: der erste Treffer gilt (oai-searchbot und chatgpt-user vor allgemeineren Namen).
CRAWLERS = (
    ("googlebot", "google"), ("bingbot", "bing"), ("perplexity", "perplexity"),
    ("oai-searchbot", "openai-search"), ("gptbot", "gptbot"), ("chatgpt-user", "chatgpt-user"),
    ("claudebot", "claudebot"), ("claude-user", "claude-user"), ("duckduck", "duckduckgo"),
    ("yandex", "yandex"), ("applebot", "apple"), ("ccbot", "commoncrawl"), ("bytespider", "bytespider"),
    ("amazonbot", "amazon"),
)


def _crawler(ua: str) -> str | None:
    low = (ua or "")[:400].lower()
    for needle, name in CRAWLERS:
        if needle in low:
            return name
    return None


def _mcp_class(ua: str) -> str:
    """Programmklasse eines POST /mcp aus dem User-Agent: dieselbe endliche Menge wie die Funnel-Kampagne
    von create_call (mcp_server.client_campaign: ua-<produkt>, ua-prober, ua-other, c-unknown), nie Freitext."""
    try:
        from .mcp_server import client_campaign  # noqa: PLC0415

        return client_campaign("", ua)
    except Exception:  # noqa: BLE001  (Messung bricht nie den Trichter ab)
        return "c-unknown"


def _landing(day: date) -> dict:
    """Zählt Landing-Aufrufe des UTC-Tages. Nichts Personenbezogenes verlässt die Funktion."""
    main = _log_path()
    if not main.exists():
        raise FileNotFoundError("caddy access log missing")
    start, end = _day_bounds(day)
    prefixes = {(day + timedelta(days=d)).strftime("%Y/%m/%d") for d in (-1, 0, 1)}
    day_prefix = day.strftime("%Y/%m/%d")
    views: Counter[tuple[str, str]] = Counter()
    other_src: Counter[str] = Counter()  # unbekannte Quellen sichtbar halten (nur gültige Tags)
    direct_ref: Counter[str] = Counter()  # direct-Landings je Referrer-Host (nur Host)
    devices = _device_zero()              # gezählte Landings je Geräteklasse (nur aus dem UA)
    from_sub: Counter[str] = Counter()    # self_nav auf "/" mit Referer-Pfad auf einer Unterseite
    pv: Counter[tuple[str, str, str, str, str]] = Counter()   # (Gruppe, Quelle, Kampagne, Ref-Host, UA-Klasse)
    pv_ex = {"bots": 0, "probes": 0, "internal": 0, "self_nav": 0}
    bots = probes = internal = self_nav = 0
    crawl: dict[str, dict[str, int]] = {}        # GET 200 je Crawler: Ratgeber, Startseite, sitemap/robots/llms
    crawl_pages: dict[str, set[str]] = {}        # verschiedene Ratgeber je Crawler, hinaus geht die Anzahl
    mcp_req: Counter[str] = Counter()            # POST /mcp je Programmklasse (07.12., Stufe "verbindet sich")
    mcp_from: dict[str, set[str]] = {}           # Absender je Klasse, nur im Speicher: hinaus geht die Anzahl
    for path in _log_files(main, start):
        for line in _open_lines(path):
            if line[:10] not in prefixes:
                continue
            i = line.find("{")
            if i < 0:
                continue
            try:
                d = json.loads(line[i:])
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            ts = d.get("ts")
            if isinstance(ts, int | float):
                if not start <= ts < end:
                    continue
            elif line[:10] != day_prefix:
                continue
            req = d.get("request")
            if (isinstance(req, dict) and req.get("method") == "POST" and d.get("status") in (200, 202)
                    and urlsplit(str(req.get("uri") or "")).path == "/mcp"):
                kl = _mcp_class(_user_agent(req))
                mcp_req[kl] += 1
                mcp_from.setdefault(kl, set()).add(str(req.get("client_ip") or req.get("remote_ip") or ""))
                continue
            if not isinstance(req, dict) or req.get("method") != "GET" or d.get("status") != 200:
                continue
            bot = _crawler(_user_agent(req))
            if bot:   # Suchmaschinen und KI-Crawler (07.12.): holen sie Ratgeber oder nur die Startseite?
                cpath = urlsplit(str(req.get("uri") or "")).path
                row = crawl.setdefault(bot, {"guides": 0, "home": 0, "meta": 0})
                if cpath.startswith(("/guides/", "/anleitung/")):
                    row["guides"] += 1
                    crawl_pages.setdefault(bot, set()).add(cpath.removesuffix(".html"))
                elif cpath in ("/", "/en"):
                    row["home"] += 1
                elif cpath in ("/sitemap.xml", "/robots.txt", "/llms.txt"):
                    row["meta"] += 1
            parts = urlsplit(str(req.get("uri") or ""))
            group = None
            if parts.path != "/":
                group = page_group(parts.path)
                if group is None:
                    continue
            q: dict[str, str] = {}
            for k, v in parse_qsl(parts.query, keep_blank_values=True):
                q.setdefault(k.lower(), v)
            probe = any(not k.startswith("utm_") and k not in _LANDING_KEYS for k in q)
            ua = _user_agent(req)
            is_int = _internal(d) or bool(_HEADLESS_RE.search(ua))
            is_bot = not ua.strip() or bool(_BOT_RE.search(ua))
            host = referrer_host(req)
            src = norm_source(q["utm_source"]) if q.get("utm_source", "").strip() else "direct"
            cmp = _norm_utm(q["utm_campaign"]) if src != "direct" and q.get("utm_campaign", "").strip() else ""
            if group is not None:
                # Unterseite: eigener Zähler, nie Landing (Trichter bleibt auf der Startseite)
                ex = ("probes" if probe else "internal" if is_int else "bots" if is_bot
                      else "self_nav" if is_own_host(host) else "")
                if ex:
                    pv_ex[ex] += 1
                else:
                    pv[(group, src, cmp, host, ua_class(ua))] += 1
                continue
            if probe:
                probes += 1
                continue
            if is_int:
                internal += 1
                continue
            if is_bot:
                bots += 1
                continue
            if is_own_host(host):
                # Weiterklicken innerhalb von voicehook.ai ist kein Einstieg, seit 24.11. auch mit UTM
                # in der Adresse (Regel c, Zweitprüfung #1008). Gemessen 18.-23.11.: 0 solche Aufrufe.
                self_nav += 1
                g = _own_referrer_group(req)
                if g:
                    from_sub[g] += 1
                continue
            if q.get("utm_source", "").strip():
                key = (norm_source(q["utm_source"]), _norm_utm(q["utm_campaign"]) if q.get("utm_campaign", "").strip() else "")
                if key[0] == "other":
                    other_src[_norm_utm(_source_slug(q["utm_source"]))] += 1
            else:
                key = ("direct", "")
                direct_ref[host] += 1
            views[key] += 1
            devices[device_class(ua)] += 1
    rows = [
        {"utm_source": s, "utm_campaign": c, "views": n}
        for (s, c), n in sorted(views.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    host_n: Counter[str] = Counter()
    cmp_n: Counter[str] = Counter()
    for k, n in pv.items():
        host_n[k[3]] += n
        if k[2]:
            cmp_n[k[2]] += n
    keep = {h for h, _ in sorted(host_n.items(), key=lambda kv: (-kv[1], kv[0]))[:PV_HOSTS_MAX]}
    keep_c = {c for c, _ in sorted(cmp_n.items(), key=lambda kv: (-kv[1], kv[0]))[:PV_HOSTS_MAX]}
    folded = set(host_n) - keep
    folded_c = set(cmp_n) - keep_c
    pv_rows: Counter[tuple[str, str, str, str, str]] = Counter()
    for (g, s_, c, h, u), n in pv.items():
        pv_rows[(g, s_, c if not c or c in keep_c else PV_HOSTS_REST, h if h in keep else PV_HOSTS_REST, u)] += n
    return {
        "landing": rows,
        "landing_total": sum(views.values()),
        # Unbekannte Quellen, die unter "other" zählen (Top 10, nur der normierte Tag): damit
        # neue Kampagnen-Quellen auffallen und in KNOWN_SOURCES/VH_FUNNEL_SOURCES kommen.
        "landing_other_sources": [{"utm_source": k, "views": n}
                                  for k, n in sorted(other_src.items(), key=lambda kv: (-kv[1], kv[0]))[:10]],
        "landing_direct_referrers": dict(sorted(direct_ref.items(), key=lambda kv: (-kv[1], kv[0]))),
        "bot_views_excluded": bots,
        "probe_views_excluded": probes,
        "views_excluded_internal": internal,
        "views_excluded_self_nav": self_nav,
        "landing_rule": LANDING_RULE,
        "home_from_subpage_referrer": {g: from_sub.get(g, 0) for g in PAGE_GROUPS},
        "page_views_by_group": {g: sum(n for k, n in pv.items() if k[0] == g and k[4] == "browser")
                                for g in PAGE_GROUPS},
        "page_views": [{"group": g, "utm_source": s, "utm_campaign": c, "referrer_host": h, "ua_class": u, "views": n}
                       for (g, s, c, h, u), n in sorted(pv_rows.items(), key=lambda kv: (-kv[1], kv[0]))],
        "page_views_hosts_folded": len(folded),
        "page_views_campaigns_folded": len(folded_c),
        "page_views_excluded": pv_ex,
        # Verbindungen zum MCP-Server je Programmklasse (07.12.): der MCP-Trichter (mcp_stages) zählt erst
        # ab create_call; ob Programme /mcp überhaupt erreichen, stand nirgends. requests = beantwortete
        # POST /mcp, senders = verschiedene Absender (bei ua-claude-user Ausgangsadressen von claude.ai,
        # keine Nutzerzahl). Eigene und fremde Verbindungen sind hier nicht trennbar.
        "mcp_connects": {k: {"requests": n, "senders": len(mcp_from.get(k, ()))}
                         for k, n in sorted(mcp_req.items(), key=lambda kv: (-kv[1], kv[0]))},
        # Abrufe durch Suchmaschinen und KI-Crawler (07.12.): 01.-07.12. holte Google die Startseite 54-mal,
        # einen Ratgeber einmal; OpenAI und Claude keinen. Zählt unabhängig vom Seiten-Trichter (Bots zählen
        # dort ohnehin nicht). guide_pages = verschiedene Ratgeber, meta = sitemap.xml, robots.txt, llms.txt.
        "crawler_fetches": {b: {**v, "guide_pages": len(crawl_pages.get(b, ()))}
                            for b, v in sorted(crawl.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))},
        "_landing_by_device": devices,   # nur für _stages (landet dort in by_device)
    }


# ----- Calls und Aufladungen aus SQLite (nur lesend) ----------------------------

def _ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)


def _exempt_accounts(bconn: sqlite3.Connection, ids: set[str]) -> set[str]:
    """Konten aus `ids`, die in VH_FREE_EXEMPT_ACCOUNTS stehen (Logik wie
    freetier.account_exempt, aber über die nur-lesende Verbindung)."""
    allowed = freetier.exempt_accounts()
    if not allowed or not ids:
        return set()
    out = set()
    for acc in ids:
        rows = bconn.execute(
            "SELECT o.provider, o.subject FROM accounts a"
            " JOIN oauth_identities o ON o.email = a.email"
            " WHERE a.id = ? AND a.email_verified_at IS NOT NULL",
            (acc,),
        ).fetchall()
        if any((r[0], str(r[1])) in allowed for r in rows):
            out.add(acc)
    return out


def _calls_and_topups(day: date, now: float) -> dict:
    start, end = _day_bounds(day)
    iso = day.isoformat()
    state = _state_dir()
    complete = start >= now - FREE_ROOMS_KEEP_DAYS * 86400

    free_rows: list[tuple[str, str, int, str | None]] = []
    fpath = state / "freetier.sqlite"
    if fpath.exists():
        fconn = _ro(fpath)
        try:
            free_rows = fconn.execute(
                "SELECT room, keys, exempt, account FROM free_rooms"
                " WHERE created_at >= ? AND created_at < ?",
                (start, end),
            ).fetchall()
        finally:
            fconn.close()

    wallet_rows: list[tuple[str, str]] = []
    topup_count, topup_cents = 0, 0
    acc_new: int | None = None
    checkouts: dict | None = None
    bpath = state / "billing.sqlite"
    exempt_acc: set[str] = set()
    if bpath.exists():
        bconn = _ro(bpath)
        try:
            wallet_rows = bconn.execute(
                "SELECT room, account_id FROM room_wallets WHERE substr(created_at, 1, 10) = ?",
                (iso,),
            ).fetchall()
            row = bconn.execute(
                "SELECT COUNT(*), COALESCE(SUM(amount_cents), 0) FROM stripe_sessions"
                " WHERE substr(processed_at, 1, 10) = ?",
                (iso,),
            ).fetchone()
            topup_count, topup_cents = int(row[0]), int(row[1])
            # Konten und Bezahlvorgänge des Tages, unabhängig von einem Raum (Befund 07.12.: ein Konto vom
            # 03.12. mit begonnenem, nicht abgeschlossenem Bezahlvorgang über 15 EUR stand in keiner Stufe,
            # weil "signup" nur je Raum zählt). Nur Zählwerte. Interne Konten (Freiliste, Test-Domain
            # .invalid) sind nicht mitgezählt. Fehlt eine Tabelle (alter Stand): null statt 0.
            try:
                new_acc = [r[0] for r in bconn.execute(
                    "SELECT id FROM accounts WHERE substr(created_at, 1, 10) = ? AND email NOT LIKE '%.invalid'",
                    (iso,))]
                acc_new = len(set(new_acc) - _exempt_accounts(bconn, set(new_acc)))
            except sqlite3.OperationalError:
                acc_new = None
            try:
                co = bconn.execute(
                    "SELECT c.account_id, c.amount_cents, s.session_id IS NOT NULL FROM checkout_sessions c"
                    " LEFT JOIN stripe_sessions s ON s.session_id = c.session_id"
                    " LEFT JOIN accounts a ON a.id = c.account_id"
                    " WHERE substr(c.created_at, 1, 10) = ? AND COALESCE(a.email, '') NOT LIKE '%.invalid'",
                    (iso,)).fetchall()
                ex = _exempt_accounts(bconn, {r[0] for r in co})
                co = [r for r in co if r[0] not in ex]
                paid = {r[0] for r in co if r[2]}
                # Zwei Klicks sind zwei Vorgänge (Review #1071): deshalb zusätzlich je Konto. accounts_open
                # = Konten, die am Tag begonnen und keinen ihrer Vorgänge abgeschlossen haben. open_eur ist die
                # Summe begonnener, nicht bezahlter Vorgänge, KEIN entgangener Umsatz.
                checkouts = {"started": len(co), "completed": sum(1 for r in co if r[2]),
                             "open_eur": round(sum(r[1] for r in co if not r[2]) / 100, 2),
                             "accounts": len({r[0] for r in co}),
                             "accounts_open": len({r[0] for r in co} - paid)}
            except sqlite3.OperationalError:
                checkouts = None
            accounts = {a for _r, _k, _e, a in free_rows if a} | {a for _r, a in wallet_rows if a}
            exempt_acc = _exempt_accounts(bconn, accounts)
        finally:
            bconn.close()

    exempt_keys = freetier.exempt_keys()
    internal: set[str] = set()
    free: set[str] = set()
    for room, keys, exempt, account in free_rows:
        ks = [k for k in (keys or "").split(",") if k]
        if exempt or (account and account in exempt_acc) or any(k in exempt_keys for k in ks):
            internal.add(room)
        else:
            free.add(room)
    wallet: set[str] = set()
    for room, account in wallet_rows:
        if room in internal or account in exempt_acc:
            internal.add(room)
        elif room not in free:
            wallet.add(room)

    review_calls = 0  # Review-Demo-Raum (review_room.py): eigener Topf, immer intern
    rpath = state / "review.sqlite"
    if rpath.exists():
        rconn = _ro(rpath)
        try:
            row = rconn.execute("SELECT calls FROM review_usage WHERE day = ?", (iso,)).fetchone()
            review_calls = int(row[0]) if row else 0
        except sqlite3.OperationalError:  # Tabelle fehlt (nie benutzt)
            review_calls = 0
        finally:
            rconn.close()

    return {
        "calls_started": {
            "free": len(free) if complete else None,
            "wallet": len(wallet),
            "total": len(free) + len(wallet) if complete else None,
        },
        "calls_complete": complete,
        "calls_excluded_internal": len(internal) + review_calls,
        "topups": {"count": topup_count, "sum_eur": round(topup_cents / 100, 2)},
        "accounts_created": acc_new, "checkouts": checkouts,
        "_internal": internal, "_exempt_acc": exempt_acc,   # nur für _stages, nie ausgegeben
    }


# ----- Zusammenbau, Cache, Endpoint --------------------------------------------

# ----- Stufen je Quelle (Teil 2/3, Variante A: Raum-Etikett, funnel_store) ----------------

DEVICE_STAGES = ("landing", "call_started", "setup_copied", "invite_copied", "agent_joined", "call_1min_agent",
                 "topup_count")   # Stufen mit Geräteklasse (by_device)
STAGE_KEYS = ("landing", "call_started", "setup_copied", "invite_copied", "agent_joined", "call_1min_agent",
              "login", "signup", "returning", "topup_count", "topup_eur")
TOPUP_LOOKBACK_DAYS = 30   # Aufladung zählt zur Quelle des letzten etikettierten Raums des Kontos


def _ledger_rooms(bconn: sqlite3.Connection, rooms: list[str]) -> dict[str, tuple[float, str | None]]:
    """{room: (max duration_s, account_id)} aus call_ledger (nur lesend; Tabelle optional)."""
    out: dict[str, tuple[float, str | None]] = {}
    for i in range(0, len(rooms), 500):
        part = rooms[i:i + 500]
        try:
            rows = bconn.execute(
                f"SELECT room, MAX(duration_s), MAX(account_id) FROM call_ledger WHERE room IN ({','.join('?' * len(part))})"
                " GROUP BY room", part).fetchall()
        except sqlite3.OperationalError:
            return {}
        out.update({r: (float(d or 0), a) for r, d, a in rows})
    return out


def _stages(day: date, landing_rows: list[dict], internal: set[str], exempt_acc: set[str],
            landing_by_device: dict[str, int] | None = None) -> dict:
    """Matrix Quelle x Stufe für den Tag, nur Summen. Interne Räume/Konten zählen nicht.
    landing: Landing-Aufrufe der Quelle; call_started: etikettierte Räume des Tages;
    setup_copied (Einrichtungs-Einzeiler kopiert, egal welcher Tab)/invite_copied/agent_joined:
    Markierungen am Raum; call_1min_agent: Agent + call_ledger
    duration_s >= 60; login: verschiedene Konten an diesen Räumen, dazu Räume mit Stufe
    "login" ohne Konto in den Tabellen (je Raum 1); signup: davon heute angelegt bzw. Stufe
    "signup" am Raum; returning: davon mit einem Call an einem früheren Tag (call_ledger);
    topup_*: heute gutgeschriebene Aufladungen (stripe_sessions), zugeordnet über das Konto
    zum letzten etikettierten Raum der letzten 30 Tage."""
    from . import funnel_store  # noqa: PLC0415

    start, end = _day_bounds(day)
    iso_start = datetime.fromtimestamp(start, UTC).isoformat()
    m: dict[str, dict] = {}

    def row(src: str) -> dict:
        return m.setdefault(src, dict.fromkeys(STAGE_KEYS, 0))

    by_dev = {k: _device_zero() for k in DEVICE_STAGES}
    for dk, n in (landing_by_device or {}).items():
        by_dev["landing"][dk] += n
    for r in landing_rows:
        row(r["utm_source"])["landing"] += r["views"]
    labels, stages = funnel_store.read(start - TOPUP_LOOKBACK_DAYS * 86400, end)
    dev_of = funnel_store.devices(start - TOPUP_LOOKBACK_DAYS * 86400, end)
    all_today = [r for r, v in labels.items() if start <= v[2] < end]   # vor dem Abzug der internen Räume
    labels = {r: v for r, v in labels.items() if r not in internal}
    state = _state_dir()
    acc_of: dict[str, str] = {}
    registered: set[str] = set()   # Raum wirklich angelegt (Gratis- oder Wallet-Eintrag); create_call erst beim Öffnen
    fpath = state / "freetier.sqlite"
    if fpath.exists() and labels:
        fconn = _ro(fpath)
        try:
            for room, acc in fconn.execute("SELECT room, account FROM free_rooms").fetchall():
                if room in labels:
                    registered.add(room)
                    if acc:
                        acc_of[room] = acc
        finally:
            fconn.close()
    bpath = state / "billing.sqlite"
    ledger: dict[str, tuple[float, str | None]] = {}
    acc_created: dict[str, str] = {}
    earlier: set[str] = set()
    topups: list[tuple[str, int]] = []
    if bpath.exists():
        bconn = _ro(bpath)
        try:
            names = list(labels)
            for i in range(0, len(names), 500):
                part = names[i:i + 500]
                for room, acc in bconn.execute(
                        f"SELECT room, account_id FROM room_wallets WHERE room IN ({','.join('?' * len(part))})", part):
                    registered.add(room)
                    acc_of.setdefault(room, acc)
            ledger = _ledger_rooms(bconn, names)
            for room, (_d, acc) in ledger.items():
                if acc:
                    acc_of.setdefault(room, acc)
            accs = {a for a in acc_of.values() if a}
            for acc in accs:
                r = bconn.execute("SELECT created_at FROM accounts WHERE id = ?", (acc,)).fetchone()
                if r:
                    acc_created[acc] = str(r[0])
                try:
                    if bconn.execute("SELECT 1 FROM call_ledger WHERE account_id = ? AND started_at < ? LIMIT 1",
                                     (acc, iso_start)).fetchone():
                        earlier.add(acc)
                except sqlite3.OperationalError:
                    pass
            topups = [(str(a), int(c)) for a, c in bconn.execute(
                "SELECT account_id, amount_cents FROM stripe_sessions WHERE substr(processed_at, 1, 10) = ?",
                (day.isoformat(),)).fetchall()]
        finally:
            bconn.close()
    today = {r: v for r, v in labels.items() if start <= v[2] < end}
    seen_acc: dict[str, set[str]] = {}
    stage_only: dict[str, list[int]] = {}   # Quelle -> [login, signup] aus room_stage ohne Konto
    for room, (src, _cmp, _t) in today.items():
        acc = acc_of.get(room)
        st = stages.get(room, set())
        if room not in registered or (acc and acc in exempt_acc) or "internal" in st:
            continue
        x = row(src)
        hits = {
            "call_started": True,
            "setup_copied": any(s.startswith("setup:") for s in st),
            "invite_copied": "invite" in st,
            "agent_joined": "agent" in st,
            "call_1min_agent": "agent" in st and ledger.get(room, (0.0, None))[0] >= 60,
        }
        dk = dev_of.get(room, "unknown")
        dk = dk if dk in DEVICE_KEYS else "unknown"
        for k, hit in hits.items():
            x[k] += hit
            by_dev[k][dk] += hit
        if acc:
            seen_acc.setdefault(src, set()).add(acc)
        elif "login" in st:   # Anmeldung am Raum ohne Konto in den Tabellen (funnel_store.mark_login)
            so = stage_only.setdefault(src, [0, 0])
            so[0] += 1
            so[1] += "signup" in st
    for src, accs in seen_acc.items():
        x = row(src)
        x["login"] = len(accs)
        x["signup"] = sum(1 for a in accs if acc_created.get(a, "")[:10] == day.isoformat())
        x["returning"] = sum(1 for a in accs if a in earlier)
    for src, (n_login, n_signup) in stage_only.items():
        x = row(src)
        x["login"] += n_login
        x["signup"] += n_signup
    last_src: dict[str, tuple[float, str, str]] = {}   # Konto -> (Zeit, Quelle, Raum) des letzten Raums
    for room, (src, _cmp, t) in labels.items():
        acc = acc_of.get(room)
        if acc and acc not in exempt_acc and (acc not in last_src or t > last_src[acc][0]):
            last_src[acc] = (t, src, room)
    cents: dict[str, int] = {}
    for acc, c in topups:
        if acc in exempt_acc or acc not in last_src:
            continue
        _t, src, room = last_src[acc]
        row(src)["topup_count"] += 1
        dk = dev_of.get(room, "unknown")
        by_dev["topup_count"][dk if dk in DEVICE_KEYS else "unknown"] += 1
        cents[src] = cents.get(src, 0) + c
    for src, c in cents.items():
        row(src)["topup_eur"] = round(c / 100, 2)
    return {"stages": dict(sorted(m.items())), "by_device": by_dev,
            "call_owner": _call_owner(all_today, stages, internal, exempt_acc, acc_of)}


def _call_owner(rooms: list[str], stages: dict[str, set[str]], internal: set[str], exempt_acc: set[str],
                acc_of: dict[str, str]) -> dict:
    """Je Klasse aus funnel_store.CREATOR_STAGES und AGENT_KIND_STAGES: {"total": n, "internal": k} für die
    etikettierten Räume des Tages. Anders als die Stufen-Matrix zählt das hier die internen Räume MIT und weist
    sie getrennt aus (Team 08.12.: sonst sind die Zahlen vor allem wir selbst, und man sieht es nicht). Intern
    wie calls_excluded_internal: Raum in `internal`, Stufe "internal" am Raum oder Ausnahme-Konto. Nur Summen."""
    from . import funnel_store  # noqa: PLC0415

    keys = (*funnel_store.CREATOR_STAGES, *funnel_store.AGENT_KIND_STAGES, *funnel_store.PAGE_STAGES)
    out = {k: {"total": 0, "internal": 0} for k in keys}
    # Kreuzzahl für den Standardweg der Startseite: Raum auf der Seite OHNE Konto gestartet, und der Agent kam
    # als Anrufer bzw. als Gast. Vor dem Fix (Karte XXXXXXXX) war das immer Gast.
    out["page_none_agent_caller"] = {"total": 0, "internal": 0}
    out["page_none_agent_guest"] = {"total": 0, "internal": 0}
    for room in rooms:
        st = stages.get(room, set())
        acc = acc_of.get(room)
        is_int = room in internal or "internal" in st or bool(acc and acc in exempt_acc)
        for k in keys:
            if k in st:
                out[k]["total"] += 1
                out[k]["internal"] += is_int
        if "page_none" in st:
            for kind in ("agent_caller", "agent_guest"):
                if kind in st:
                    out[f"page_none_{kind}"]["total"] += 1
                    out[f"page_none_{kind}"]["internal"] += is_int
    return out


def compute(day: date, now: float | None = None) -> dict:
    """Tageszahlen berechnen (schreibt nichts)."""
    now = time.time() if now is None else now
    out: dict = {"day": day.isoformat(), "tz": "UTC"}
    out.update(_landing(day))
    out.update(_calls_and_topups(day, now))
    internal, exempt_acc = out.pop("_internal"), out.pop("_exempt_acc")
    out.update(_stages(day, out["landing"], internal, exempt_acc, out.pop("_landing_by_device")))
    out["csp_reports"] = csp_report.day_summary(day)
    from . import funnel_store  # noqa: PLC0415  (zyklischer Import)

    out["pre_stages"] = funnel_store.read_pre(*_day_bounds(day))
    out["mcp_stages"] = funnel_store.read_mcp(*_day_bounds(day))
    out["attribution"] = ATTRIBUTION
    out["generated_at"] = datetime.fromtimestamp(now, UTC).isoformat(timespec="seconds")
    return out


KEEP_MONTHS = 25
# Neu berechnen nur, solange Caddy-Log (7 Tage, prune_logs) und free_rooms (7 Tage) den Tag
# vollständig haben: der Tag selbst muss jünger als 7 volle Tage sein.
RECOMPUTE_MAX_AGE_DAYS = 6
_last_cache_purge = 0.0


def _months_before(day: date, months: int) -> date:
    y, m = divmod(day.year * 12 + (day.month - 1) - months, 12)
    m += 1
    last = [31, 29 if (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)) else 28, 31, 30, 31, 30,
            31, 31, 30, 31, 30, 31][m - 1]
    return date(y, m, min(day.day, last))


def purge_cache(now: float | None = None, *, force: bool = False) -> int:
    """Tagesdateien älter als KEEP_MONTHS Monate löschen. Gibt die Anzahl gelöschter zurück."""
    global _last_cache_purge
    now = time.time() if now is None else now
    if not force and now - _last_cache_purge < 86400:
        return 0
    _last_cache_purge = now
    cut = _months_before(datetime.fromtimestamp(now, UTC).date(), KEEP_MONTHS)
    n = 0
    d = _state_dir() / "funnel"
    if not d.is_dir():
        return 0
    for p in d.glob("*.json"):
        try:
            if date.fromisoformat(p.stem) < cut:
                p.unlink()
                n += 1
        except (ValueError, OSError):
            continue
    return n


def _cache_path(day: date) -> Path:
    return _state_dir() / "funnel" / f"{day.isoformat()}.json"


def _write_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(mode=0o750, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".funnel-", suffix=".json", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, sort_keys=False)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o640)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def parse_day(raw: str | None, today: date) -> date:
    if raw is None or raw == "":
        return today - timedelta(days=1)
    if not _DAY_RE.match(raw):
        raise HTTPException(status_code=400, detail="day must be YYYY-MM-DD")
    try:
        day = date.fromisoformat(raw)
    except ValueError:
        raise HTTPException(status_code=400, detail="day must be YYYY-MM-DD") from None
    if day > today:
        raise HTTPException(status_code=400, detail="day is in the future")
    return day


def funnel_for(day: date, now: float | None = None, *, persist: bool = True) -> dict:
    """Abgeschlossener Tag: aus Datei oder einmal berechnen + ablegen. Heute: live."""
    now = time.time() if now is None else now
    today = datetime.fromtimestamp(now, UTC).date()
    if day < today:
        path = _cache_path(day)
        if path.exists():
            with path.open(encoding="utf-8") as f:
                data = json.load(f)
            if "csp_reports" not in data:  # Cache aus der Zeit vor csp_report
                data["csp_reports"] = csp_report.day_summary(day)
            data.setdefault("views_excluded_internal", None)  # Cache von vor dem Cookie: unbekannt
            data.setdefault("stages", None)                    # Cache von vor den Stufen: unbekannt
            data.setdefault("landing_direct_referrers", None)  # Cache von vor dem 20.10.: unbekannt
            data.setdefault("views_excluded_self_nav", None)   # Cache von vor dem 20.10.: unbekannt
            data.setdefault("by_device", None)                 # Cache von vor dem 21.10.: unbekannt
            data.setdefault("pre_stages", None)                # Cache von vor dem 24.10.: unbekannt
            data.setdefault("mcp_stages", None)                # Cache von vor dem 01.12.: unbekannt
            data.setdefault("mcp_connects", None)              # Cache von vor dem 07.12.: unbekannt
            data.setdefault("call_owner", None)                # Cache von vor dem 08.12.: unbekannt
            data.setdefault("crawler_fetches", None)           # Cache von vor dem 07.12.: unbekannt
            data.setdefault("landing_rule", "home-v1")         # Cache von vor PR B: nur Pfad "/"
            for k in ("home_from_subpage_referrer", "page_views_by_group", "page_views", "page_views_excluded"):
                data.setdefault(k, None)                       # Cache von vor PR B: unbekannt
            return data
        data = compute(day, now)
        if persist and not _suspicious_empty(day, data, now):
            _write_atomic(path, data)
            purge_cache(now)
        return data
    return compute(day, now)


def _suspicious_empty(day: date, data: dict, now: float) -> bool:
    """Plausibilitäts-Guard: ein abgeschlossener Tag innerhalb der Log-Aufbewahrung ohne
    einen einzigen Aufruf (weder Landing noch Bot noch Probe noch intern) heißt fast sicher,
    dass die Logs für den Tag nicht gelesen wurden (11.10.: rotierte Datei übersehen). So ein
    Ergebnis wird geliefert, aber nie als Tagesdatei gespeichert; der nächste Abruf rechnet neu."""
    today = datetime.fromtimestamp(now, UTC).date()
    if day < today - timedelta(days=RECOMPUTE_MAX_AGE_DAYS):
        return False
    empty = not any(data.get(k) for k in ("landing_total", "bot_views_excluded", "probe_views_excluded",
                                          "views_excluded_internal", "views_excluded_self_nav"))
    if empty:
        logger.warning("[funnel] %s: no log lines in retention window, not cached", day.isoformat())
    return empty


def stages_7d(day: date, now: float | None = None, first: dict | None = None) -> dict:
    """Matrix Quelle x Stufe summiert über day und die 6 Tage davor (topup_eur auf Cent)."""
    now = time.time() if now is None else now
    total: dict[str, dict] = {}
    by_dev = {k: _device_zero() for k in DEVICE_STAGES}
    days = 0
    dev_days = 0
    rules: set[str] = set()
    for i in range(7):
        d = day - timedelta(days=i)
        if i == 0 and first is not None:
            data = first
        elif _cache_path(d).exists() or d >= datetime.fromtimestamp(now, UTC).date() - timedelta(days=6):
            data = funnel_for(d, now)   # ältere Tage ohne Datei nie nachberechnen (Logs nach 7 Tagen weg)
        else:
            continue
        bd = data.get("by_device")
        if bd:
            dev_days += 1
            for k in DEVICE_STAGES:
                for dk in DEVICE_KEYS:
                    by_dev[k][dk] += int((bd.get(k) or {}).get(dk) or 0)
        st = data.get("stages")
        if not st:
            continue
        days += 1
        rules.add(data.get("landing_rule") or "home-v1")
        for src, row in st.items():
            t = total.setdefault(src, dict.fromkeys(STAGE_KEYS, 0))
            for k in STAGE_KEYS:
                t[k] = round(t[k] + (row.get(k) or 0), 2) if k == "topup_eur" else t[k] + (row.get(k) or 0)
    return {"from": (day - timedelta(days=6)).isoformat(), "to": day.isoformat(), "days": days,
            "stages": dict(sorted(total.items())), "by_device": by_dev, "device_days": dev_days,
            "landing_rules": sorted(rules)}   # mehr als eine Regel: Summe mischt Zählregeln


# ----- Schrittdauern je Übergang (23.10., Inhaber Variante A) ------------------------------

DUR_STEPS = ("landing", "call_started", "setup_invite", "agent_joined", "call_1min_agent", "login", "topup")
DUR_DAYS_DEFAULT = 7
DUR_DAYS_MAX = 35            # = funnel_store.KEEP_DAYS (Raum-Etiketten)
PRODUCT_SOURCES = frozenset({"create-call", "invite", "agent-join"})   # Räume ohne Landing-Aufruf


def _iso_ts(v: object) -> float | None:
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _pct(vals: list[float], q: float) -> float | None:
    """Quantil mit linearer Interpolation (wie numpy default); leer -> None."""
    if not vals:
        return None
    xs = sorted(vals)
    pos = (len(xs) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (pos - lo), 1)


def _exempt_all(bconn: sqlite3.Connection) -> set[str]:
    """Alle Konto-IDs der Ausnahme-Konten (VH_FREE_EXEMPT_ACCOUNTS), für den Abgleich mit den
    Konten, die beim Lesen an den Räumen stehen (free_rooms, room_wallets, call_ledger)."""
    allowed = freetier.exempt_accounts()
    if not allowed:
        return set()
    out = set()
    for acc, prov, sub in bconn.execute(
            "SELECT a.id, o.provider, o.subject FROM accounts a JOIN oauth_identities o ON o.email = a.email"
            " WHERE a.email_verified_at IS NOT NULL").fetchall():
        if (prov, str(sub)) in allowed:
            out.add(acc)
    return out


def _room_times(day: date, days: int) -> tuple[dict[str, dict[str, float]], dict[str, str]]:
    """Zeitstempel je Raum und Schritt für die Räume, die in den `days` Tagen bis einschließlich
    `day` angelegt wurden (interne Räume und Ausnahme-Konten raus, nur wirklich angelegte Räume
    wie in _stages). -> ({room: {step: ts}}, {room: source}). Nur lesend, nichts verlässt die
    Funktion außer Zeiten und Quelle."""
    from . import funnel_store  # noqa: PLC0415

    _s, end = _day_bounds(day)
    since = end - days * 86400
    tl = funnel_store.timeline(since, end)
    if not tl:
        return {}, {}
    state = _state_dir()
    names = list(tl)
    acc_of: dict[str, tuple[str, float]] = {}       # Raum -> (Konto, Zeitpunkt der Verknüpfung)
    registered: set[str] = set()
    internal: set[str] = set()
    exempt_keys = freetier.exempt_keys()
    fpath = state / "freetier.sqlite"
    if fpath.exists():
        fconn = _ro(fpath)
        try:
            for room, keys, exempt, acc in fconn.execute("SELECT room, keys, exempt, account FROM free_rooms").fetchall():
                if room not in tl:
                    continue
                registered.add(room)
                if exempt or any(k in exempt_keys for k in (keys or "").split(",") if k):
                    internal.add(room)
                if acc:
                    acc_of[room] = (acc, tl[room]["created_at"])
        finally:
            fconn.close()
    ledger: dict[str, tuple[float, float, float]] = {}   # Raum -> (erster Start, max Dauer, Ende)
    exempt_ids: set[str] = set()
    acc_created: dict[str, float] = {}
    bpath = state / "billing.sqlite"
    if bpath.exists():
        bconn = _ro(bpath)
        try:
            for i in range(0, len(names), 500):
                part = names[i:i + 500]
                marks = ",".join("?" * len(part))
                for room, acc, created in bconn.execute(
                        f"SELECT room, account_id, created_at FROM room_wallets WHERE room IN ({marks})", part):
                    registered.add(room)
                    t = _iso_ts(created)
                    if acc and t is not None and (room not in acc_of or t < acc_of[room][1]):
                        acc_of[room] = (acc, max(t, tl[room]["created_at"]))
                try:
                    for room, acc, st, dur in bconn.execute(
                            f"SELECT room, account_id, started_at, duration_s FROM call_ledger WHERE room IN ({marks})",
                            part):
                        t = _iso_ts(st)
                        if t is None:
                            continue
                        f, d, e = ledger.get(room, (t, 0.0, t))
                        ledger[room] = (min(f, t), max(d, float(dur or 0)), max(e, t + float(dur or 0)))
                        if acc and room not in acc_of:
                            acc_of[room] = (acc, max(t, tl[room]["created_at"]))
                except sqlite3.OperationalError:
                    pass
            exempt_ids = _exempt_all(bconn)
            for acc in {a for a, _t in acc_of.values()}:
                r = bconn.execute("SELECT created_at FROM accounts WHERE id = ?", (acc,)).fetchone()
                t = _iso_ts(r[0]) if r else None
                if t is not None:
                    acc_created[acc] = t
        finally:
            bconn.close()
    times: dict[str, dict[str, float]] = {}
    source: dict[str, str] = {}
    for room, r in tl.items():
        acc = acc_of.get(room)
        st = r["stages"]
        if room not in registered or room in internal or "internal" in st or (acc and acc[0] in exempt_ids):
            continue
        t: dict[str, float] = {"call_started": r["created_at"]}
        if r["landing_at"] is not None:
            t["landing"] = r["landing_at"]
        si = [v for s, v in st.items() if s == "invite" or s.startswith("setup:")]
        if si:
            t["setup_invite"] = min(si)
        if "agent" in st:
            t["agent_joined"] = st["agent"]
            led = ledger.get(room)
            if led and led[1] >= 60:
                t["call_1min_agent"] = max(st["agent"], led[0]) + 60.0
        logins = [v for v in (st.get("login"), acc[1] if acc else None) if v is not None]
        if logins:
            t["login"] = min(logins)
        if acc and acc[0] in acc_created and acc_created[acc[0]] >= r["created_at"]:
            t["signup"] = acc_created[acc[0]]
        elif "signup" in st:
            t["signup"] = st["signup"]
        if "topup" in st:   # beim Bezahlen dem Raum zugeordnet (billing_routes._funnel_topup)
            t["topup"] = st["topup"]
        times[room] = t
        source[room] = r["source"]
    return times, source


def _transition(rooms: list[str], times: dict[str, dict[str, float]], a: str, b: str,
                base: int | None = None) -> dict:
    """n = Räume mit Schritt a UND b; base = Räume mit Schritt a (bei landing: Landing-Aufrufe);
    Dauer nur, wenn beide Zeitstempel da sind und b nicht vor a liegt (n_timed)."""
    reached_a = [r for r in rooms if a in times[r]]
    both = [r for r in rooms if b in times[r] and (a == "landing" or a in times[r])]
    durs = [times[r][b] - times[r][a] for r in both if a in times[r] and times[r][b] >= times[r][a]]
    base = len(reached_a) if base is None else base
    return {"base": base, "n": len(both), "n_timed": len(durs), "median_s": _pct(durs, 0.5),
            "p75_s": _pct(durs, 0.75),
            "drop_rate": round(1 - len(both) / base, 3) if base else None}


def durations(day: date, now: float | None = None, days: int = DUR_DAYS_DEFAULT,
              landing_by_source: dict[str, int] | None = None, landing_days: set[str] | None = None) -> dict:
    """Schrittdauern je Übergang (Landing -> Call -> Einrichtung/Einladung -> Agent -> 1 Min mit
    Agent -> Login -> Aufladung) für die Räume der `days` Tage bis `day`, gesamt und je Quelle.
    landing_by_source: Landing-Aufrufe je Quelle über die Tage `landing_days` (ISO-Daten, für die
    es Landing-Zahlen gibt). Landing -> Call gestartet zählt n und Dauern nur aus Räumen dieser
    Tage, damit n nie Räume ohne passende Basis enthält; Räume der Produkt-Quellen
    create-call/invite/agent-join zählen dort nicht, sie haben keinen Landing-Aufruf.
    Wird bei jeder Antwort neu gebildet, nie gespeichert."""
    from . import funnel_store  # noqa: PLC0415

    times, source = _room_times(day, days)
    landing_by_source = landing_by_source or {}
    landing_days = landing_days or set()
    rooms = sorted(times)
    by_src: dict[str, list[str]] = {}
    for r in rooms:
        by_src.setdefault(source[r], []).append(r)
    out: dict[str, dict] = {}
    for a, b in zip(DUR_STEPS, DUR_STEPS[1:], strict=False):
        key = f"{a}->{b}"
        if a == "landing":
            def _land(rs: list[str]) -> list[str]:
                return [r for r in rs if source[r] not in PRODUCT_SOURCES and datetime.fromtimestamp(
                    times[r]["call_started"], UTC).date().isoformat() in landing_days]
            tot = _transition(_land(rooms), times, a, b, base=sum(landing_by_source.values()))
            srcs = (set(by_src) | {s for s, v in landing_by_source.items() if v}) - PRODUCT_SOURCES
            per = {s: _transition(_land(by_src.get(s, [])), times, a, b, base=int(landing_by_source.get(s, 0)))
                   for s in sorted(srcs)}
        else:
            tot = _transition(rooms, times, a, b)
            per = {s: _transition(rs, times, a, b) for s, rs in sorted(by_src.items())}
        tot["by_source"] = per
        out[key] = tot
    signups = sum(1 for r in rooms if "signup" in times[r])
    d_from = (day - timedelta(days=days - 1)).isoformat()
    return {"from": d_from, "to": day.isoformat(), "days": days,
            "rooms": len(rooms), "landing_days": len(landing_days), "signups": signups,
            "topups_unassigned": funnel_store.unassigned(d_from, day.isoformat()).get("topup", 0),
            "steps": list(DUR_STEPS), "transitions": out}


def _landing_window(day: date, now: float, days: int, first: dict | None,
                    rules: set[str] | None = None) -> tuple[dict[str, int], set[str]]:
    """Landing-Aufrufe je Quelle über `days` Tage bis `day` aus den Tageszahlen (Datei bzw. live,
    ältere Tage ohne Datei nie nachberechnen, wie stages_7d). -> (Quelle -> Aufrufe, Tage mit
    Landing-Zahl als ISO-Daten). rules (optional) sammelt die Zählregeln der gelesenen Tage."""
    total: Counter[str] = Counter()
    have: set[str] = set()
    today = datetime.fromtimestamp(now, UTC).date()
    for i in range(days):
        d = day - timedelta(days=i)
        if i == 0 and first is not None:
            data = first
        elif _cache_path(d).exists() or d >= today - timedelta(days=6):
            data = funnel_for(d, now)
        else:
            continue
        rows = data.get("landing")
        if rows is None:
            continue
        have.add(d.isoformat())
        if rules is not None:
            rules.add(data.get("landing_rule") or "home-v1")
        for r in rows:
            total[r["utm_source"]] += int(r.get("views") or 0)
    return dict(total), have


# ----- Interner Browser (geheimer Link) ------------------------------------------

def internal_mark_token() -> str:
    """Token des geheimen Links: HMAC(VOICEHOOK_LIVE_KEY, "vh-internal-mark"). Kein eigenes
    Secret nötig; der Admin-Schlüssel selbst steht nie in einer URL. Leer ohne Schlüssel."""
    key = os.environ.get("VOICEHOOK_LIVE_KEY", "")
    return hmac.new(key.encode(), b"vh-internal-mark", "sha256").hexdigest() if key else ""


@router.get("/api/internal-mark")
def internal_mark(token: str = "", off: str = "") -> Response:
    """Markiert DIESEN Browser als intern (Cookie vh_int=1, 400 Tage) bzw. mit off=1 wieder
    nicht. Der Parameter heißt token: Caddy schwärzt ihn im Log. Falsch/ohne Schlüssel: 404.
    Link lokal erzeugen (Schlüssel aus dem eigenen Secret-Store, Wert nie ausgeben oder loggen):
      printf %s "$VOICEHOOK_LIVE_KEY" | python3 -c 'import hmac,sys; k=sys.stdin.read().strip();
        print("https://voicehook.ai/api/internal-mark?token=" + hmac.new(k.encode(),
        b"vh-internal-mark", "sha256").hexdigest())'
    """
    want = internal_mark_token()
    if not want or not token or not hmac.compare_digest(token, want):
        raise HTTPException(status_code=404, detail="not found")
    r = RedirectResponse("/", status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    if off in ("1", "true", "yes"):
        r.delete_cookie(INTERNAL_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    else:
        set_internal_cookie(r)
    return r


def set_internal_cookie(r: Response) -> None:
    r.set_cookie(INTERNAL_COOKIE, "1", max_age=INTERNAL_COOKIE_MAX_AGE, path="/", secure=True,
                 httponly=True, samesite="lax")


class FunnelEvent(BaseModel):
    room: str = Field("", max_length=64)           # leer nur bei Vor-Raum-Stufen (PRE_STAGES)
    stage: str = Field(..., min_length=1, max_length=16)
    src: str | None = Field(None, max_length=80)   # utm_source der Seite, nur bei Vor-Raum-Stufen
    tab: str | None = Field(None, max_length=16)   # nur bei "setup": Tab-Name (SETUP_TABS)


@router.post("/api/funnel/event", status_code=204)
def funnel_event(ev: FunnelEvent, request: Request) -> Response:
    """Stufe am Raum melden ("invite": Einladung kopiert/geteilt; "setup": Einrichtungs-
    Einzeiler kopiert, mit Tab-Name; "login": im Call angemeldet, zählt nur mit gültigem
    X-Wallet-Token eines angemeldeten Kontos, das Konto prüft der Server). Zählt nur für
    etikettierte Räume, sonst nichts; Antwort immer 204 (verrät nichts über Räume)."""
    from . import billing_routes, funnel_store  # noqa: PLC0415

    if ev.stage in funnel_store.PRE_STAGES:
        funnel_store.count_pre(ev.stage, ev.src)
    elif ev.stage in funnel_store.CLIENT_STAGES and len(ev.room) >= 4:
        funnel_store.mark(ev.room, ev.stage, tab=ev.tab)
    elif ev.stage == "login":
        try:
            acc = billing_routes.logged_in_account(request)
            if acc:
                funnel_store.mark_login(ev.room, acc, account_created=account_created_ts(acc))
        except Exception as e:  # noqa: BLE001  Funnel bricht nie etwas ab
            logger.warning("[funnel] login event failed: %s", type(e).__name__)
    return Response(status_code=204)


def account_created_ts(acc: str) -> float | None:
    """created_at des Kontos (für "signup": Konto erst nach dem Raum angelegt), nur lesend."""
    bpath = _state_dir() / "billing.sqlite"
    if not bpath.exists():
        return None
    bconn = _ro(bpath)
    try:
        r = bconn.execute("SELECT created_at FROM accounts WHERE id = ?", (acc,)).fetchone()
    finally:
        bconn.close()
    return _iso_ts(r[0]) if r else None


@router.get("/api/admin/funnel")
def admin_funnel(request: Request, day: str | None = None, recompute: str = "", dur_days: int = DUR_DAYS_DEFAULT) -> dict:
    """Anonyme Tageszahlen (nur Admin, Bearer VOICEHOOK_LIVE_KEY). Doku: Modulkopf.
    recompute=1: abgeschlossenen Tag neu aus Logs/DBs berechnen und die Tagesdatei
    überschreiben (z. B. Tage aus der Zeit vor den Stufen). Nur solange die Quellen den Tag
    noch vollständig haben (RECOMPUTE_MAX_AGE_DAYS, Logs 7 Tage), sonst 409."""
    _require_admin(request)
    if not 1 <= dur_days <= DUR_DAYS_MAX:
        raise HTTPException(status_code=400, detail=f"dur_days must be 1..{DUR_DAYS_MAX}")
    now = time.time()
    today = datetime.fromtimestamp(now, UTC).date()
    d = parse_day(day, today)
    try:
        if recompute in ("1", "true", "yes"):
            if d >= today:
                raise HTTPException(status_code=400, detail="recompute only for closed days (today is always live)")
            if d < today - timedelta(days=RECOMPUTE_MAX_AGE_DAYS):
                raise HTTPException(status_code=409, detail=(
                    f"day older than log retention ({RECOMPUTE_MAX_AGE_DAYS} days): sources incomplete, cache kept"))
            fresh = compute(d, now)
            if _suspicious_empty(d, fresh, now):
                raise HTTPException(status_code=503, detail="no log lines for this day found, cache kept")
            _write_atomic(_cache_path(d), fresh)
            logger.info("[funnel] %s recomputed", d.isoformat())
        data = dict(funnel_for(d, now))
        data["stages_7d"] = stages_7d(d, now, first=data)
        rules: set[str] = set()
        land, land_days = _landing_window(d, now, dur_days, data, rules)
        data["durations"] = durations(d, now, dur_days, land, land_days)
        data["durations"]["landing_rules"] = sorted(rules)   # mehr als eine: Quote mischt Zählregeln
        return data
    except (OSError, sqlite3.Error) as e:
        logger.error("[funnel] %s failed: %s", d.isoformat(), type(e).__name__)
        raise HTTPException(status_code=503, detail="funnel sources unreadable") from None
