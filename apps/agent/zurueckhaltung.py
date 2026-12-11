"""Delta hält sich zurück, wenn der eigene Haupt-Agent übernimmt (Produktentscheidung 08.12.: „dass die Sachen, die ich sage,
an Claude weitergegeben werden, in jedem Fall“; Bedingungen aus Review #1129).

Delta gibt KEINE eigene Sachantwort ([antwort]-Text), wenn ALLES gilt:
- Weiterleitung (solo_wake) und Knotenpunkt sind an,
- die Person, die gesprochen hat, ist der Konto-Inhaber (speaker_owner; bei Gästen antwortet Delta wie bisher),
- Delta wurde nicht beim Namen angesprochen,
- es gibt einen Haupt-Agenten (solo_wake.main_owner_agent) und der LIEST nachweislich mit: Sekunden seit seinem
  letzten Lesen (alive.OperatorAlive.unread_s, nur aus read_s, #1127) unter lesewache.read_max_s(). Ohne read_s
  (CLI bis Teil B) ist das unbekannt -> Delta antwortet wie bisher (lieber Delta als Stille);
- Delta hat für diesen Agenten nicht gerade die Rückfallzeit ausgelöst (siehe unten).
Statt der Antwort sagt Delta höchstens alle ACK_GAP_S „<Agent> arbeitet dran.“, sonst nichts.

Rückfallzeit: Sagt der Agent nach einer Abgabe binnen FALLBACK_S nichts (keine say), meldet Delta „<Agent>
antwortet gerade nicht“ und antwortet selbst; für diesen Agenten gilt die Zurückhaltung dann HOLD_OFF_S lang nicht.
Nur Logik und Zustand; sprechen und neu entscheiden tut der Worker.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import lang as call_lang
from .guide import agent_refs

ACK_GAP_S = 20.0
FALLBACK_S = 15.0
HOLD_OFF_S = 120.0


def silent_sentence(name: str | None, first_person: bool = False) -> str:
    if first_person:
        return call_lang.pick("Ich antworte gerade nicht. Ich sage dir, was ich weiß.",
                              "I'm not answering right now. Here's what I know.")
    refs = agent_refs(name)
    who = f"{refs['nom'][:1].upper()}{refs['nom'][1:]}"
    return call_lang.pick(f"{who} antwortet gerade nicht. Ich sage dir, was ich weiß.",
                          f"{who} isn't answering right now. Here's what I know.")


FALLBACK_MAX_S = 60.0   # hat der Agent seit der Abgabe gelesen oder gearbeitet: so lange warten (Auflage #1129)


@dataclass
class Zurueckhaltung:
    ack_at: float = -1e18
    # ident -> (Abgabe-Zeit, letzte say davor, letzte Arbeit davor)
    open: dict[str, tuple[float, float, float]] = field(default_factory=dict)
    hold_off: dict[str, float] = field(default_factory=dict)             # ident -> bis wann nicht zurückhalten
    fallbacks: int = 0

    def check(self, *, now: float, enabled: bool, speaker_owner: bool, delta_named: bool, ident: str | None,
              unread_s: float | None, read_max: float) -> bool:
        """Hält Delta sich bei diesem Turn zurück? Ohne Nebenwirkung (die Abgabe vermerkt erst commit, am Ende
        des Stroms und nur ohne Werkzeug-Aufruf, Auflage #1129)."""
        if not enabled or not speaker_owner or delta_named or ident is None or unread_s is None:
            return False
        if read_max <= 0 or unread_s >= read_max:
            return False
        return now >= self.hold_off.get(ident, -1e18)

    def commit(self, *, now: float, ident: str, last_say: float | None, last_work: float | None) -> str:
        """Abgabe vermerken. -> "ack" (Quittung sprechen) oder "" (still)."""
        self.open.setdefault(ident, (now, -1e18 if last_say is None else float(last_say),
                                     -1e18 if last_work is None else float(last_work)))
        if now - self.ack_at >= ACK_GAP_S:
            self.ack_at = now
            return "ack"
        return ""

    def due(self, now: float, last_say: dict[str, float], last_work: dict[str, float] | None = None,
            unread: dict[str, float | None] | None = None) -> list[str]:
        """Agenten, für die Delta jetzt einspringt (einmal). Hat der Agent seit der Abgabe gesprochen: erledigt.
        Hat er seit der Abgabe gelesen (unread kleiner als die Zeit seit der Abgabe) oder gearbeitet: er ist dran,
        warten bis FALLBACK_MAX_S. Sonst nach FALLBACK_S."""
        out = []
        for ident, (t0, say0, work0) in list(self.open.items()):
            if float(last_say.get(ident, -1e18)) > say0:
                self.open.pop(ident, None)
                continue
            worked = float((last_work or {}).get(ident, -1e18)) > work0
            u = (unread or {}).get(ident)
            read_since = u is not None and u < now - t0
            limit = FALLBACK_MAX_S if (worked or read_since) else FALLBACK_S
            if now - t0 >= limit:
                self.open.pop(ident, None)
                self.hold_off[ident] = now + HOLD_OFF_S
                self.fallbacks += 1
                out.append(ident)
        return out
