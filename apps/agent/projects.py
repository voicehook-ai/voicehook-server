"""Projekt eines Absenders: Voicehook, Produkt, Kunden, Sonstiges (feste Standard-Gruppen ohne Firmenbezug).

Grundlage für den Fokus-Filter der Call-Seite ("zeig mir jetzt nur noch Voicehook") und für den
Schnappschuss zu einer Entscheidung (decisions.Hub.snapshot_for). Abgeleitet aus Session-Name,
Helfer-Name und cwd/Repo; ein Helfer darf es mit dem Feld `project` (status/activity) selbst
setzen. Reine Logik, deterministisch, kein Modellurteil.
"""

from __future__ import annotations

import re

VOICEHOOK, PRODUKT, KUNDEN, SONSTIGES = "voicehook", "produkt", "kunden", "sonstiges"
PROJECTS = (VOICEHOOK, PRODUKT, KUNDEN, SONSTIGES)
LABELS = {VOICEHOOK: ("Voicehook", "Voicehook"), PRODUKT: ("Produkt", "Product"),
          KUNDEN: ("Kunden", "Customers"), SONSTIGES: ("Sonstiges", "Other")}
PROJECT_MAX = 40

_RULES = (
    (VOICEHOOK, re.compile(r"(?:^|[^a-z])(?:voicehook\w*|vh(?:[-_ ]|$|\d)\w*|ring[-_ ]?lab\w*)", re.I)),
    (PRODUKT, re.compile(r"(?:^|[^a-z])(?:produkt\w*|product\w*)", re.I)),
    (KUNDEN, re.compile(r"(?:^|[^a-z])kunde\w*", re.I)),
)
# Gesprochen bzw. getippt: "Voicehook", "Produkt", "Kunden", "alles"
_SPOKEN = (
    (VOICEHOOK, re.compile(r"\b(?:voice\s*hook|voicehook|vh)\b", re.I)),
    (PRODUKT, re.compile(r"\b(?:produkt\w*|products?)\b", re.I)),
    (KUNDEN, re.compile(r"\b(?:kunden?\w*|customers?)\b", re.I)),
    (SONSTIGES, re.compile(r"\b(?:sonstige[sn]?|rest|other|misc)\b", re.I)),
)


def _norm(v: object) -> str:
    return " ".join(str(v or "").split())[:200]


def project_of(*names: object, override: object = None) -> str:
    """Projekt aus Namen/Pfaden (erster Treffer gewinnt) bzw. dem Override des Helfers."""
    o = normalize_project(override)
    if o:
        return o
    for raw in names:
        s = _norm(raw)
        if not s:
            continue
        for part in re.split(r"[/\\:]", s)[::-1] + [s]:   # Pfad: letzter Teil zuerst (Repo-Name)
            for key, pat in _RULES:
                if pat.search(part.strip()):
                    return key
    return SONSTIGES


def normalize_project(v: object) -> str | None:
    """Feld `project` eines Helfers bzw. ein gesprochener Name -> Projekt-Schlüssel oder None."""
    s = _norm(v)
    if not s or len(s) > PROJECT_MAX:
        return None
    low = s.lower().replace(" ", "")
    if low in PROJECTS:
        return low
    for key, pat in _SPOKEN:
        if pat.search(s):
            return key
    return None


def label(key: str, en: bool = False) -> str:
    de_, en_ = LABELS.get(key, LABELS[SONSTIGES])
    return en_ if en else de_
