"""Lese-Regel im laufenden Call (Produktentscheidung 08.12., live im Call: "Wenn ein Call läuft, muss der Agent, der
hauptsächlich mit ihm spricht, spätestens alle 30 Sekunden neue Ereignisse lesen", erzwungen, nicht als Rat).

Gemeint ist jeder Agent, der in den letzten TALKING_S Sekunden per say mit der Person gesprochen hat; stille
Agenten im Datenkanal fallen nicht darunter (sonst warnt Delta für zehn Köpfe). Gezählt wird nur LESEN
(`next`/`listen`), nicht status oder activity: Ein Agent, der arbeitet und dabei nie liest, hört die Person
nicht. Hat ein solcher Agent länger als read_max_s() nicht gelesen und ist ein Mensch im Raum, sagt Delta es
einmal an; liest er wieder, sagt Delta kurz, dass er zurück ist. Höchstens eine Warnung je Agent in REPEAT_S,
nie während die Person spricht (dann beim nächsten Takt). Nur Logik und Zustand; sprechen tut relay.py.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from . import lang as call_lang
from .guide import agent_refs

READ_MAX_ENV = "VOICEHOOK_READ_MAX_S"
READ_MAX_DEFAULT = 30.0
TALKING_S = 300.0    # wer in den letzten 5 Minuten per say gesprochen hat, "spricht hauptsächlich mit ihm"
REPEAT_S = 300.0     # höchstens eine Warnung je Agent in 5 Minuten


def read_max_s() -> float:
    """Grenze in Sekunden (Env VOICEHOOK_READ_MAX_S, Standard 30). 0 oder negativ: Regel aus."""
    import math  # noqa: PLC0415

    try:
        v = float(os.environ.get(READ_MAX_ENV, "") or READ_MAX_DEFAULT)
    except ValueError:
        return READ_MAX_DEFAULT
    return v if math.isfinite(v) else READ_MAX_DEFAULT   # inf/nan: Standard (Auflage #1127)


def warn_sentence(name: str | None, first_person: bool = False) -> str:
    if first_person:
        return call_lang.pick("Ich lese gerade nicht mit. Ich melde mich, sobald ich wieder zuhöre.",
                              "I'm not reading along right now. I'll say so when I'm listening again.")
    refs = agent_refs(name)
    who = f"{refs['nom'][:1].upper()}{refs['nom'][1:]}"
    return call_lang.pick(f"{who} liest gerade nicht mit. Ich sage Bescheid, wenn {refs['nom']} wieder zuhört.",
                          f"{who} is not reading along right now. I'll tell you when they're listening again.")


def back_sentence(name: str | None, first_person: bool = False) -> str:
    if first_person:
        return call_lang.pick("Ich höre wieder zu.", "I'm listening again.")
    refs = agent_refs(name)
    who = f"{refs['nom'][:1].upper()}{refs['nom'][1:]}"
    return call_lang.pick(f"{who} hört wieder zu.", f"{who} is listening again.")


@dataclass
class LeseWache:
    """Zustand je Agent: gewarnt (wartet auf "wieder da") und Zeitpunkt der letzten Warnung."""

    warned: set[str] = field(default_factory=set)
    warned_at: dict[str, float] = field(default_factory=dict)

    def check(self, now: float, agents: dict[str, tuple[float | None, float | None]], *, human: bool,
              user_speaking: bool, limit: float | None = None) -> list[tuple[str, str]]:
        """agents: ident -> (Sekunden seit dem letzten Lesen oder None = unbekannt, letzter say-Zeitpunkt oder None).
        -> Liste von ("warn" | "back", ident). Nie etwas ohne Menschen oder während die Person spricht."""
        limit = read_max_s() if limit is None else limit
        if limit <= 0 or not human or user_speaking:
            return []
        out: list[tuple[str, str]] = []
        for ident, (unread, said_at) in agents.items():
            if unread is None:
                continue
            if ident in self.warned:
                if unread < limit:
                    self.warned.discard(ident)
                    out.append(("back", ident))
                continue
            talking = said_at is not None and now - said_at <= TALKING_S
            if not talking or unread < limit:
                continue
            if now - self.warned_at.get(ident, -1e9) < REPEAT_S:
                continue
            self.warned.add(ident)
            self.warned_at[ident] = now
            out.append(("warn", ident))
        for ident in [i for i in self.warned if i not in agents]:   # Agent gegangen: kein "wieder da"
            self.warned.discard(ident)
        return out
