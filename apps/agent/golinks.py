"""Kurzlinks GET /go/<code> (Promo, 20.10.): 302 auf die Startseite mit utm_source/utm_campaign.

Warum: viele Landings kamen als "direct" an (kein Referrer, UTM von Apps/Kopierern
abgeschnitten). Ein kurzer Pfad ohne Query überlebt das; der Server hängt die UTM an.

Gezählt wird nicht hier, sondern wie jede Landing in admin_funnel (Caddy-Log, GET "/" mit
UTM): der Browser folgt dem 302 auf "/?utm_source=...&utm_campaign=...".

Sicherheit: das Ziel ist immer der feste Pfad "/" auf der eigenen Domain, nie ein Wert aus
der Anfrage (kein Open Redirect). Codes nur [a-z0-9-]{1,40}; unbekannt oder ungültig -> "/"
ohne UTM. Es wird nichts gespeichert oder geloggt.
"""

from __future__ import annotations

import re
from urllib.parse import urlencode

from fastapi import APIRouter
from fastapi.responses import RedirectResponse

router = APIRouter()

CODE_RE = re.compile(r"^[a-z0-9-]{1,40}$")
_UTM_VALUE_RE = re.compile(r"^[a-z0-9._-]{1,40}$")  # wie admin_funnel._UTM_RE

# Code -> (utm_source, utm_campaign). Neue Codes hier eintragen (PR), Quelle muss in
# admin_funnel.KNOWN_SOURCES stehen, sonst zählt sie als "other".
GOLINKS: dict[str, tuple[str, str]] = {
    "li-demo5": ("linkedin", "demo5"),
    "x-demo5": ("x", "demo5"),
    "gh-33300": ("github", "33300"),
    # Handy-Weiche (Paket A, 22.10.): "Am Rechner öffnen" teilt diesen Kurzlink vom Handy.
    "desk": ("desk", "mobile-gate"),
}

for _code, (_src, _cmp) in GOLINKS.items():  # Tabelle beim Import prüfen, nie zur Laufzeit raten
    assert CODE_RE.match(_code) and _UTM_VALUE_RE.match(_src) and _UTM_VALUE_RE.match(_cmp), _code


def target(code: str) -> str:
    """Ziel-URL (immer relativ, Pfad "/") für einen Kurzlink-Code."""
    code = (code or "").strip().lower()
    if not CODE_RE.match(code):
        return "/"
    hit = GOLINKS.get(code)
    if not hit:
        # Promo 21.10.: jeder gueltige Code ist ein Kanal (/go/hn, /go/reddit), ohne Tabelleneintrag.
        # Der Funnel normiert ihn (Aliase wie hn -> hackernews), Unbekanntes zaehlt als "other"
        # und steht in landing_other_sources.
        return "/?" + urlencode({"utm_source": code, "utm_medium": "go", "utm_campaign": "go"})
    return "/?" + urlencode({"utm_source": hit[0], "utm_campaign": hit[1]})


@router.get("/go/{code:path}", include_in_schema=False)  # :path: auch "a/b" oder %2F landet hier -> "/"
def go(code: str) -> RedirectResponse:
    return RedirectResponse(target(code), status_code=302, headers={"Cache-Control": "no-store"})


@router.get("/go", include_in_schema=False)
@router.get("/go/", include_in_schema=False)
def go_empty() -> RedirectResponse:
    return RedirectResponse("/", status_code=302, headers={"Cache-Control": "no-store"})
