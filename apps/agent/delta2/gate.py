"""Wer bekommt Delta 2? Eine Regel für Server (Dispatch) und Worker (Beitritt), fail-closed (Review #963 F2/F5).

Delta 2 rechnet (noch) nichts ab. Darum nur ein Raum, dessen Konto
- in VOICEHOOK_DELTA2_ACCOUNTS steht (kommagetrennt; leer oder "off" = aus),
- von der Abrechnung ausgenommen ist (freetier.account_exempt, VH_FREE_EXEMPT_ACCOUNTS),
- und an keine fremde Zahler-Wallet gebunden ist (vocab.room_payer == Konto oder keine Bindung).
Jeder Lesefehler: False (dann der bestehende Worker)."""

from __future__ import annotations

import logging
import os

logger = logging.getLogger("voicehook.delta2")

ENV_ACCOUNTS = "VOICEHOOK_DELTA2_ACCOUNTS"


def accounts() -> set[str]:
    raw = os.environ.get(ENV_ACCOUNTS, "").strip().strip("\"'")
    if not raw or raw.lower() == "off":
        return set()
    return {a.strip() for a in raw.split(",") if a.strip()}


def room_allowed(room: str) -> bool:
    accs = accounts()
    if not accs or not room:
        return False
    try:
        from .. import freetier, vocab
        from ..kanban_account import account_for_room

        acc = account_for_room(room) or ""
        if acc not in accs or not freetier.account_exempt(acc):
            return False
        payer = vocab.room_payer(room)
        return payer in (None, "", acc)
    except Exception as e:  # noqa: BLE001
        logger.warning("[delta2] gate %s: %s", room, type(e).__name__)
        return False
