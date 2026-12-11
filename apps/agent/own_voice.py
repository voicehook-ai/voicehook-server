"""Eigene geklonte Stimmen im Power-Modus (Karte XXXXXXXX; Produktentscheidung 06.11. „komplett für alle. Ist
freigegeben“, Hörurteil 10.11. 14:10 „klingt nach mir … kann so benutzt werden“).

Die Referenz (<id>.wav + <id>.txt, Transkript) liegt auf der Box in VOICEHOOK_POWER_OWN_VOICE_DIR/<konto>/
(Secret-Ordner, 0600, nie im Repo): jede Stimme gehört genau einem Konto, kein anderes sieht oder nutzt sie. Sie geht beim Start der Sprachkarte EINMAL per POST
/v1/voices/<id> an das Eco-Gateway, das sie nur im Arbeitsspeicher hält (nie auf Platte, weg mit der
Karte). Danach spricht /v1/audio/speech mit voice=<id> über Qwen3-TTS Base.

Freigabe je Konto: VOICEHOOK_POWER_OWN_VOICE_ACCOUNTS = Komma-Liste von Konto-IDs oder "*" (alle).
Leer = aus. Bewusster, sichtbarer Schalter (umkehrbar), keine stille Grenze.
Nie Inhalte oder Referenzdaten loggen.
"""
from __future__ import annotations

import base64
import os
import re
from pathlib import Path

ENV_ACCOUNTS = "VOICEHOOK_POWER_OWN_VOICE_ACCOUNTS"
ENV_DIR = "VOICEHOOK_POWER_OWN_VOICE_DIR"
_ID = re.compile(r"^[a-z][a-z0-9_]{1,23}$")
# Geschlecht für den Google-Rückfall, falls die Karte ausfällt (Default männlich wie Delta)
ENV_GENDER = "VOICEHOOK_POWER_OWN_VOICE_GENDER"   # "<id>:f,<id2>:m"


def _dir() -> Path | None:
    raw = os.environ.get(ENV_DIR, "").strip()
    return Path(raw) if raw else None


def _acc_dir(account: str | None) -> Path | None:
    """Referenzen gehören GENAU einem Konto: <DIR>/<konto>/<id>.wav + <id>.txt (Timo-Review #914: eine
    Stimme für die ganze Box hätte mit "*" jedem Konto Inhabers Stimme gegeben, Identitätsmissbrauch)."""
    d = _dir()
    if d is None or not account or "/" in account or account.startswith("."):
        return None
    sub = d / account
    return sub if sub.is_dir() else None


def ids(account: str | None) -> list[str]:
    """Eigene Stimmen DIESES Kontos mit vollständiger Referenz (wav + txt), sortiert."""
    d = _acc_dir(account)
    if d is None:
        return []
    out = []
    for wav in sorted(d.glob("*.wav")):
        vid = wav.stem.lower()
        if _ID.match(vid) and (d / f"{wav.stem}.txt").is_file():
            out.append(vid)
    return out


def known(vid: str | None) -> bool:
    """Gibt es diese Stimm-ID bei irgendeinem Konto? Nur für die Namensauflösung der TTS; ob ein Konto
    sie nutzen darf, prüft is_own(vid, konto)."""
    d = _dir()
    if not vid or d is None or not d.is_dir() or not _ID.match(vid):
        return False
    return any((sub / f"{vid}.wav").is_file() and (sub / f"{vid}.txt").is_file() for sub in d.iterdir() if sub.is_dir())


def is_own(vid: str | None, account: str | None) -> bool:
    return bool(vid) and allowed(account) and vid in ids(account)


def label(vid: str) -> str:
    return vid.replace("_", " ").title()


def gender(vid: str) -> str:
    for part in os.environ.get(ENV_GENDER, "").split(","):
        k, _, g = part.partition(":")
        if k.strip().lower() == vid and g.strip() in ("f", "m"):
            return g.strip()
    return "m"


def allowed(account: str | None) -> bool:
    """Ist die Funktion "eigene Stimme" für dieses Konto an? Leer = aus, "*" = für alle Konten. Welche
    Stimmen es gibt, steht trotzdem nur im eigenen Ordner des Kontos."""
    raw = os.environ.get(ENV_ACCOUNTS, "").strip()
    if not raw or not account:
        return False
    items = {x.strip() for x in raw.split(",") if x.strip()}
    return "*" in items or account in items


def for_account(account: str | None) -> list[dict]:
    """Für die Konto-Seite: [{id, label, gender}] der EIGENEN Stimmen oder [] (aus bzw. keine)."""
    if not allowed(account):
        return []
    return [{"id": v, "label": label(v), "gender": gender(v)} for v in ids(account)]


def ref_payload(vid: str, account: str | None) -> dict | None:
    """{ref_audio (data-URL), ref_text} für POST /v1/voices/<id>; None ohne Referenz dieses Kontos."""
    d = _acc_dir(account)
    if d is None or not is_own(vid, account):
        return None
    return {"ref_audio": "data:audio/wav;base64," + base64.b64encode((d / f"{vid}.wav").read_bytes()).decode(),
            "ref_text": (d / f"{vid}.txt").read_text(encoding="utf-8").strip()}
