"""Lebenszeichen des externen Agenten (operator.alive), Produktentscheidung 02.10.2026.

Die voicehook-agent CLI (ab 0.8.0) sendet auf Topic `operator.alive` alle 10 s
{"alive": true, "ts", "idle_s"}, solange ihr Brain `next`/`say` aktiv bedient, und
einmal {"alive": false} beim Verlassen. Verwaist (niemand bedient sie) sendet sie
nichts. Daraus folgt pro Raum:

- legacy:      Agent im Raum, hat noch nie ein Lebenszeichen geschickt (alte CLI)
               -> gilt als erreichbar, Verhalten wie bisher.
- erreichbar:  letztes alive:true höchstens ALIVE_STALE_S alt.
- unerreichbar: Agent im Raum, aber alive:false oder kein Lebenszeichen seit
               ALIVE_STALE_S. Delta sagt dann den festen Satz statt zu warten.
"""

from __future__ import annotations

from . import lang as call_lang
from .core import MARK_SYSTEM
from .guide import agent_refs

TOPIC_ALIVE = "operator.alive"
TOPIC_WORKING = "operator.working"  # Worker -> Browser: {op, on} Chip-Zustand "arbeitet" (P0 10.10.)
ALIVE_STALE_S = 20.0  # 2 verpasste Lebenszeichen (10 s Takt) = hört nicht zu
# idle_s höchstens so groß: das Brain steckt in `next` (Bridge: 0 solange `next` läuft) und
# bekommt den Nutzer-Turn sofort (Wartesatz-Drossel, outfilter.py)
NEXT_IDLE_MAX_S = 2.0
# "Agent gerade nicht aktiv" (Produktentscheidung 21.10., Variante-A-Rest): die Bridge (MCP/HTTP) sendet das
# Lebenszeichen stellvertretend weiter, solange die Session lebt (bis idle_timeout bzw. 10 Min),
# auch wenn der Agent seinen Turn beendet hat und gar nicht mehr abholt. Sein idle_s wächst
# dann (Zeit seit dem letzten next/say/status/activity). Ab AGENT_IDLE_S gilt er als nicht
# aktiv: Delta sagt das ehrlich statt "beschäftigt, die Antwort kommt gleich".
# 45 s: ein MCP-`next` wartet höchstens mcp_server.NEXT_MAX_S (50 s) und kehrt danach sofort
# zurück, ein bedienender Agent ist zwischen zwei Abrufen also nur Sekunden idle; ein
# arbeitender Agent setzt idle_s mit status/activity zurück. 45 s liegt klar über der
# Bridge-Pause AWAY_S (8 s) und dem "beschäftigt"-Fenster der bestehenden Tests (30 s).
AGENT_IDLE_S_DEFAULT = 45.0
# Drossel: höchstens einmal je INACTIVE_REPEAT_S und Agent, nie bei jedem Satz
INACTIVE_REPEAT_S = 120.0


def agent_idle_s() -> float:
    """Schwelle aus Env VOICEHOOK_AGENT_IDLE_S (Sekunden, > 0), sonst AGENT_IDLE_S_DEFAULT."""
    import os  # noqa: PLC0415

    try:
        v = float(os.environ.get("VOICEHOOK_AGENT_IDLE_S", "") or AGENT_IDLE_S_DEFAULT)
    except ValueError:
        return AGENT_IDLE_S_DEFAULT
    return v if v > 0 else AGENT_IDLE_S_DEFAULT


def unreachable_sentence(name: str | None) -> str:
    """Fester Satz, nichts erfunden: "Claude ist gerade nicht erreichbar." """
    from . import solo as solo_mode  # noqa: PLC0415

    if solo_mode.first_person():
        return call_lang.pick("Ich komme gerade nicht an meine Arbeit heran.",
                              "My work is out of reach right now.")
    nom = agent_refs(name)["nom"]
    if call_lang.is_en():
        return f"{nom[:1].upper()}{nom[1:]} is not reachable right now."
    return f"{nom[:1].upper()}{nom[1:]} ist gerade nicht erreichbar."


def busy_sentence(name: str | None) -> str:
    """Delta überbrückt, wenn ein Agent beschäftigt ist und kein `next` abholt (P0 10.10.):
    ohne Pronomen, nichts versprochen außer dem Notieren."""
    from . import solo as solo_mode  # noqa: PLC0415

    if solo_mode.first_person():
        return call_lang.pick("Ich bin gerade beschäftigt, die Antwort kommt gleich.",
                              "I'm busy right now, the answer is coming shortly.")
    nom = agent_refs(name)["nom"]
    who = f"{nom[:1].upper()}{nom[1:]}"
    if call_lang.is_en():
        return f"{who} is busy right now. I've noted it, an answer is coming shortly."
    return f"{who} ist gerade beschäftigt. Ich habe es notiert, die Antwort kommt gleich."


def inactive_sentence(name: str | None, n: int = 0) -> str:
    """Agent hat länger als agent_idle_s() nicht abgeholt (Produktentscheidung 21.10.): ehrlich "nicht
    aktiv", die Nachricht ist hinterlegt. Holen kann Delta ihn nicht (es gibt keinen Push an
    den Agenten), darum der Hinweis, ihn im eigenen Chat anzustoßen. n wählt die Variante."""
    from . import solo as solo_mode  # noqa: PLC0415

    if solo_mode.first_person():
        de = ("Ich bin gerade nicht aktiv. Deine Nachricht ist hinterlegt, ich sehe sie beim "
              "nächsten Abruf. Wenn es eilt, stoß mich kurz in meinem Chat an.",
              "Ich bin im Moment nicht aktiv dabei. Deine Nachricht liegt bereit; schneller geht "
              "es, wenn du mich in meinem Chat kurz anstößt.")
        en = ("I'm not active right now. Your message is stored, I'll see it on my next check. "
              "If it's urgent, give me a nudge in my chat.",
              "I'm not active at the moment. Your message is waiting for me; it's faster if you "
              "nudge me in my chat.")
    else:
        refs = agent_refs(name)
        who = f"{refs['nom'][:1].upper()}{refs['nom'][1:]}"
        akk = refs["akk"]
        de = (f"{who} ist gerade nicht aktiv. Deine Nachricht ist hinterlegt und kommt beim "
              f"nächsten Abruf an. Holen kann ich {akk} nicht; wenn es eilt, stoß {akk} kurz in "
              "deinem Chat an.",
              f"{who} ist im Moment nicht aktiv. Ich habe deine Nachricht hinterlegt. Schneller "
              f"geht es, wenn du {akk} in deinem Chat kurz anstößt.")
        en = (f"{who} is not active right now. Your message is stored and arrives on the next "
              f"check. I can't fetch {akk} myself; if it's urgent, nudge {akk} in your chat.",
              f"{who} is not active at the moment. I've stored your message. It's faster if you "
              f"nudge {akk} in your chat.")
    i = n % 2
    return call_lang.pick(de[i], en[i])


def working_sentence(name: str | None) -> str:
    """Turn abgeholt, aber 8 s lang nichts vom Agenten: Delta überbrückt kurz."""
    from . import solo as solo_mode  # noqa: PLC0415

    if solo_mode.first_person():
        return call_lang.pick("Ich bin dran.", "I'm on it.")
    nom = agent_refs(name)["nom"]
    who = f"{nom[:1].upper()}{nom[1:]}"
    return f"{who} is working on it." if call_lang.is_en() else f"{who} arbeitet dran."


class OperatorAlive:
    """Letztes Lebenszeichen des Agenten im Raum (eine Instanz je Worker-Job)."""

    def __init__(self, stale_s: float = ALIVE_STALE_S) -> None:
        self.stale_s = stale_s
        self.reset()

    def reset(self) -> None:
        self.seen = False
        self.last: float | None = None
        self.off = False
        self.idle_s: float | None = None  # idle_s des letzten Lebenszeichens
        self.bridge_idle = False          # Bridge meldet: Agent holt nicht ab (bridge.Session.bridge_idle)
        self.read_s: float | None = None  # Sekunden seit dem letzten LESEN (next/listen), lesewache.py

    def on_packet(self, data: dict, now: float) -> None:
        self.seen = True
        if data.get("alive") is False:
            self.off = True
            return
        self.off = False
        self.last = now
        idle = data.get("idle_s")
        self.idle_s = float(idle) if isinstance(idle, (int, float)) and not isinstance(idle, bool) else None
        self.bridge_idle = data.get("bridge_idle") is True
        rs = data.get("read_s")
        self.read_s = float(rs) if isinstance(rs, (int, float)) and not isinstance(rs, bool) and rs >= 0 else None

    def idle_bridge(self, now: float) -> bool:
        """Frisches Lebenszeichen einer Bridge-/MCP-Session mit bridge_idle:true: der Agent holt
        gerade nicht ab. Signal für das Delta-Gate (Delta übernimmt), hier ohne Entscheidung.
        CLI/alte Bridge ohne das Feld: immer False."""
        return (self.bridge_idle and self.seen and not self.off and self.last is not None
                and now - self.last <= self.stale_s)

    def polling(self, now: float) -> bool:
        """Frisches Lebenszeichen und das Brain wartet in `next` (idle_s klein): es erhält
        den Nutzer-Turn. Ohne idle_s (alte CLI) unbekannt -> False."""
        return (self.seen and not self.off and self.last is not None
                and now - self.last <= self.stale_s
                and self.idle_s is not None and self.idle_s <= NEXT_IDLE_MAX_S)

    def inactive(self, now: float, limit: float | None = None) -> bool:
        """Frisches Lebenszeichen, aber seit mindestens `limit` (agent_idle_s()) kein Abruf:
        idle_s des letzten Pakets plus die Zeit seither. Ohne idle_s (alte CLI): unbekannt,
        nie "nicht aktiv" (lieber "beschäftigt" als falsch)."""
        if not self.seen or self.off or self.last is None or self.idle_s is None:
            return False
        if now - self.last > self.stale_s:
            return False  # gar kein Lebenszeichen mehr: das ist "nicht erreichbar"
        return self.idle_s + (now - self.last) >= (agent_idle_s() if limit is None else limit)

    def unread_s(self, now: float) -> float | None:
        """Sekunden seit dem letzten LESEN (lesewache.py), hochgerechnet seit dem Paket. Nur aus read_s, nie
        aus idle_s: idle_s setzen auch status/activity zurück, und ein lebender, aber nicht lesender Agent
        gälte sonst als lesend (Hinweis Team 08.12.). Ohne read_s (CLI bis 0.37.x) oder ohne frisches Paket:
        None, die Regel greift dann nicht (lieber keine Warnung als eine falsche)."""
        if not self.seen or self.off or self.last is None or now - self.last > self.stale_s:
            return None
        return None if self.read_s is None else self.read_s + (now - self.last)

    def reachable(self, present: bool, now: float) -> bool:
        if not present:
            return False
        if not self.seen:
            return True  # alte CLI ohne Lebenszeichen: wie bisher
        if self.off or self.last is None:
            return False
        return now - self.last <= self.stale_s


def unreachable_block(name: str | None) -> str:
    """Prompt-Zusatz, solange der Agent nicht zuhört: fester Satz statt Wartesatz."""
    line = unreachable_sentence(name)
    if call_lang.is_en():
        return (
            f" IMPORTANT, applies until revoked: {line} Instead of any holding line, instead "
            f"of handing over and instead of a status answer you say exactly this sentence: '{line}' "
            "You wait for no answer, promise nothing and invent no answer. "
        )
    return (
        f" WICHTIG, gilt bis auf Widerruf: {line} Statt jedes Wartesatzes, statt "
        f"Weitergeben und statt einer Stand-Auskunft sagst du genau diesen Satz: '{line}' "
        "Du wartest auf keine Antwort, versprichst nichts und erfindest keine Antwort. "
    )


def live_unreachable_user(name: str | None) -> str:
    return (MARK_SYSTEM + unreachable_block(name)
            + "Nicht vorlesen, nicht darauf antworten.")


def live_reachable_user(name: str | None) -> str:
    who = agent_refs(name)["nom"]
    return (f"{MARK_SYSTEM} {who[:1].upper()}{who[1:]} ist wieder erreichbar. Der Satz "
            f"'{unreachable_sentence(name)}' gilt nicht mehr, es gelten wieder die "
            "Wartesatz-Regeln. Nicht vorlesen, nicht darauf antworten.")
