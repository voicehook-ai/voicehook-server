"""Buchhaltung je Agent (Karte XXXXXXXX/h6CSKAWu, Produktentscheidung 10.11.: „Sessionwatcher und CLI sind dasselbe … wie
eine Buchhaltung“). Der Worker kennt, was die CLI nicht sieht: Board-Alter, an den Agenten geroutete Fragen
ohne Antwort, Fragen nur als Aktivität, „wartet“ ohne Karte. Daraus je Agent eine Liste offener Lücken,
als vollständiger Stand an genau diesen Agenten (topic operator.ledger, v1, mit Ilka abgestimmt 11.11.).

Regeln: jedes Paket ist der ganze Stand (items=[] = alles erledigt); Senden bei Änderung der id-Menge,
höchstens alle LEDGER_MIN_GAP_S, sofort wenn die Liste leer wird. hint ohne Inhalte der Person, ref nur ID.
Eine Lücke schließt sich selbst, sobald die Ursache weg ist. Schwellen per Env, im Paket mitgeschickt.
question_not_decide kommt nur aus question_check (Rückfrage zugestellt, keine Reaktion), nie aus eigener
Textsuche; waiting_without_card nur aus wait_state=waiting, das der Agent selbst setzt (Review #957)."""

from __future__ import annotations

import contextlib
import logging
import os
import time
from dataclasses import dataclass, field

logger = logging.getLogger("voicehook.ledger")

TOPIC = "operator.ledger"
COUNTS_TOPIC = "vh.ledger_counts"   # Anzahl offener Posten je Agent an die Seite (Vertrag mit Team 19.11.)
CLOSED_KEEP = 200   # erledigte Rückfrage-ids je Agent; darüber fällt die älteste, gezählt und geloggt
VERSION = 1
LEDGER_MIN_GAP_S = 60.0

_THRESH_ENV = {
    "board_stale_s": ("VOICEHOOK_LEDGER_BOARD_STALE_S", 600.0),
    "unanswered_turn_s": ("VOICEHOOK_LEDGER_UNANSWERED_S", 120.0),
    "question_not_decide_s": ("VOICEHOOK_LEDGER_QUESTION_S", 60.0),
    "waiting_without_card_s": ("VOICEHOOK_LEDGER_WAITING_S", 60.0),
}


def thresholds() -> dict[str, float]:
    out = {}
    for k, (env, default) in _THRESH_ENV.items():
        try:
            v = float(os.environ.get(env, "") or default)
        except ValueError:
            v = default
        out[k] = v if v > 0 else default
    return out


def _min(s: float) -> str:
    return f"{max(1, round(s / 60))} min"


@dataclass
class AgentBook:
    """Was der Relay über einen Agenten notiert (nur Zeiten und IDs, nie Inhalte)."""
    seen_at: float
    board_at: float | None = None
    waiting_at: float | None = None          # wait_state=waiting (vom Agenten selbst gesetzt) seit
    routed: dict[str, float] = field(default_factory=dict)   # Turn-id -> gesendet um
    closed: dict = field(default_factory=dict)   # erledigte question_check-ids (decide kam), Einfügereihenfolge
    closed_dropped: int = 0                      # wegen CLOSED_KEEP verworfene älteste ids (sichtbar gezählt)


class Ledger:
    def __init__(self, clock=time.time) -> None:  # noqa: ANN001
        self.clock = clock
        self.books: dict[str, AgentBook] = {}
        self._sent: dict[str, tuple[frozenset, float]] = {}
        self._counts: dict[str, tuple[int, tuple, frozenset]] = {}   # op -> (n, kinds, Empfänger) zuletzt gesendet
        self.on_change = None   # Worker: sofort neu rechnen (Review #957 F5)

    def _kick(self) -> None:
        if self.on_change is not None:
            with contextlib.suppress(Exception):   # nie den Relay-Pfad stören
                self.on_change()

    def book(self, op: str) -> AgentBook:
        b = self.books.get(op)
        if b is None:
            b = self.books[op] = AgentBook(seen_at=self.clock())
        return b

    def forget_recipient(self, ident: str) -> None:
        """Besitzer (neu) verbunden, z. B. nach einem Seiten-Reload mit derselben identity: er hat den Stand der
        Seite verloren, also gilt er für vh.ledger_counts als neuer Empfänger (Review #1000 B1)."""
        hit = False
        for op, (n, kinds, rcpt) in list(self._counts.items()):
            if ident in rcpt:
                self._counts[op] = (n, kinds, rcpt - {ident})
                hit = True
        if hit:
            self._kick()

    # ---- Ereignisse aus dem Relay ----
    def joined(self, op: str) -> None:
        self.book(op)

    def left(self, op: str) -> None:
        self.books.pop(op, None)
        self._sent.pop(op, None)
        self._counts.pop(op, None)   # Agent weg: nichts senden, die Seite räumt selbst auf (Vertrag ein Agent)

    def board(self, op: str, waiting: bool) -> None:
        b, now = self.book(op), self.clock()
        was = b.waiting_at is not None
        b.board_at = now
        if waiting:
            b.waiting_at = b.waiting_at or now
        else:
            b.waiting_at = None
        if was and not waiting:
            self._kick()

    def decided(self, op: str, question_ids: list[str] | None = None) -> None:
        """Agent hat eine Entscheidung gestellt: offene question_check-Rückfragen und an ihn geroutete
        Fragen gelten als erledigt (Review #957 F1, F7); die ids bleiben zu, auch wenn die Meldung bleibt."""
        b = self.book(op)
        for qid in question_ids or []:
            b.closed.pop(qid, None)
            b.closed[qid] = None                       # neu oder wieder erledigt: ans Ende (jüngste)
        n = 0
        while len(b.closed) > CLOSED_KEEP:             # die älteste fällt (Review #957: nie eine beliebige)
            del b.closed[next(iter(b.closed))]
            n += 1
        if n:
            b.closed_dropped += n
            logger.info("[ledger] erledigte ids gekappt n=%d gesamt=%d", n, b.closed_dropped)
        b.routed.clear()
        self._kick()

    def routed(self, op: str, turn_id: str) -> None:
        if turn_id:
            self.book(op).routed[turn_id] = self.clock()

    def answered(self, op: str) -> None:
        """say oder tell-delta vom Agenten: alle an ihn gerouteten Fragen gelten als beantwortet."""
        b = self.book(op)
        had = bool(b.routed)
        b.routed.clear()
        if had:
            self._kick()

    # ---- Stand ----
    def items(self, op: str, open_decisions: int, questions: list[tuple[str, float]] | None = None) -> list[dict]:
        """questions: offene question_check-Rückfragen an diesen Agenten (id, seit, Unix-s), auf die er weder
        mit decide noch mit no_question reagiert hat (Review #957 F2: einzige Quelle, ref = qc-id)."""
        b = self.books.get(op)
        if b is None:
            return []
        th, now, out = thresholds(), self.clock(), []
        since = b.board_at if b.board_at is not None else b.seen_at
        if now - since >= th["board_stale_s"]:
            out.append({"id": f"board_stale:{op}", "kind": "board_stale", "since": round(since, 3), "ref": op,
                        "hint": f"Board seit {_min(now - since)} nicht aktualisiert, bitte Status setzen."})
        for tid, t in sorted(b.routed.items(), key=lambda kv: kv[1]):
            if now - t >= th["unanswered_turn_s"]:
                out.append({"id": f"unanswered_turn:{tid}", "kind": "unanswered_turn", "since": round(t, 3),
                            "ref": tid, "hint": f"Weitergegebene Frage seit {_min(now - t)} ohne Antwort per "
                                                "say oder tell-delta."})
        for qid, t in sorted(questions or [], key=lambda kv: kv[1]):
            if qid in b.closed or open_decisions or now - t < th["question_not_decide_s"]:
                continue
            out.append({"id": f"question_not_decide:{qid}", "kind": "question_not_decide", "since": round(t, 3),
                        "ref": qid, "hint": "Rückfrage zu einer Meldung offen, bitte per decide stellen oder "
                                            "no_question bestätigen."})
        if b.waiting_at is not None and not open_decisions and now - b.waiting_at >= th["waiting_without_card_s"]:
            out.append({"id": f"waiting_without_card:{op}", "kind": "waiting_without_card",
                        "since": round(b.waiting_at, 3), "ref": op,
                        "hint": "Status sagt wartet, aber keine offene Entscheidung auf dem Board."})
        return out

    def packet(self, op: str, open_decisions: int, questions: list[tuple[str, float]] | None = None) -> dict:
        return {"v": VERSION, "ts": round(self.clock(), 3), "agent": op, "thresholds": thresholds(),
                "items": self.items(op, open_decisions, questions)}

    def due(self, op: str, pkt: dict) -> bool:
        """Senden? Bei geänderter id-Menge, höchstens alle LEDGER_MIN_GAP_S; leer werden sofort."""
        ids = frozenset(i["id"] for i in pkt["items"])
        prev = self._sent.get(op)
        if prev is not None and prev[0] == ids:
            return False
        now = self.clock()
        if prev is not None and ids and now - prev[1] < LEDGER_MIN_GAP_S:
            return False
        # Erstes Paket je (Agent, Worker-Lauf) immer, auch leer (Review #957 F4): nach einem Neustart
        # behielte die CLI sonst alte Lücken.
        self._sent[op] = (ids, now)
        return True


def owner_humans(participants: object) -> list[str]:
    """Empfänger von vh.ledger_counts: nur Menschen mit dem signierten vh.owner=1, nie Gast-Menschen oder Agenten
    (gleiche Logik wie guest_ear bei Roster und Sessions)."""
    from . import humans, voiceauth  # noqa: PLC0415

    out = []
    for p in list(participants or []):
        attrs = dict(getattr(p, "attributes", None) or {})
        ident = getattr(p, "identity", "") or ""
        if humans.is_human(ident, getattr(p, "kind", None), attrs) and voiceauth.is_owner_attr(attrs):
            out.append(ident)
    return sorted(out)


def on_owner_connected(led: Ledger | None, p: object) -> None:
    """participant_connected: ist es ein Besitzer, bekommt er beim nächsten Takt den Stand neu (B1)."""
    if led is not None and owner_humans([p]):
        led.forget_recipient(getattr(p, "identity", "") or "")


def counts_payload(op: str, pkt: dict) -> dict:
    """Nur Anzahl und Arten, keine ids, keine Texte, keine Zeiten (Vertrag Team 19.11.)."""
    items = pkt.get("items") or []
    return {"v": VERSION, "agent": op, "n": len(items), "kinds": sorted({str(i.get("kind")) for i in items})}


def counts_due(led: Ledger, op: str, pkt: dict, to: list[str]) -> dict | None:
    """vh.ledger_counts senden? Nur bei geändertem n oder kinds, oder an einen neu hinzugekommenen Besitzer.
    Erstes Paket nur bei n > 0 (n=0 ist der Ausgangszustand der Seite); n fällt auf 0: Paket mit n=0.
    Ohne Empfänger wird nichts als gesendet vermerkt. -> Payload oder None."""
    pl = counts_payload(op, pkt)
    key = (pl["n"], tuple(pl["kinds"]))
    rcpt = frozenset(to)
    if not rcpt:
        return None
    prev = led._counts.get(op)
    if prev is None:
        if pl["n"] == 0:
            return None
    elif (prev[0], prev[1]) == key and rcpt <= prev[2]:
        return None
    led._counts[op] = (key[0], key[1], rcpt)
    return pl
