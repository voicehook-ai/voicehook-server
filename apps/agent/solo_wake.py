"""Der einzige Agent im Call bekommt jeden fertigen Satz der Person (Befund 07.12., Raum ivory-quiet-cobalt-S5DD).

Im Knotenpunkt (VOICEHOOK_DELTA_HUB) geht ein Satz ohne Namen nur an Delta (addressing.resolve), der Agent
wird nur geweckt, wenn Delta selbst weiterreicht. Live 07.12.: 19 fertige Nutzer-Turns, alle wake=none, drei
Weitergaben, nach der letzten acht Turns ohne Weitergabe, darunter klare Aufträge an den einzigen Agenten im
Raum. Für die Person sah das aus wie ein Agent, der nicht reagiert.

Regel (Team 07.12., Schalter VOICEHOOK_SOLO_AGENT_WAKE, seit 08.12. Standard an; mehrere eigene Agenten: der
Haupt-Agent, main_owner_agent): Ist genau EIN Agent des Konto-Inhabers
im Raum, bekommt er jeden fertigen Nutzer-Turn, den Delta nicht selbst an ihn weitergereicht hat, als
Weck-Ereignis. Das Ereignis sagt ihm, was Delta darauf hörbar geantwortet hat und wie viele Sätze von Delta
der Ausgabefilter verworfen hat, damit er nicht doppelt antwortet und weiß, wann er einspringen muss.

Kein Filter, keine Wortliste, keine Auswahl nach Inhalt: jeder Turn geht raus. Gäste ohne Schlüssel sind nie
"der eine Agent". Nur Logik und Zustand, kein Netz, kein Log mit Inhalt; die Wirkung baut worker.py.
"""

from __future__ import annotations

import contextvars
import os
from collections.abc import Callable, Iterable
from typing import Any

FLAG_ENV = "VOICEHOOK_SOLO_AGENT_WAKE"
# So lange hat Delta nach dem Turn-Ende Zeit, mit dem Sprechen zu beginnen. Danach geht das Ereignis raus mit
# "Delta hat nichts gesagt". Live 07.12. lag Deltas erster Ton 0,7 bis 3,9 s nach dem Turn-Ende ([timing] play).
WAIT_REPLY_S = 5.0
# Nach dem Ende von Deltas Ton kurz warten: der Verlaufseintrag (conversation_item_added) kommt erst danach.
SETTLE_S = 0.7
# Harte Obergrenze je Turn: spricht Delta sehr lange, geht das Ereignis trotzdem raus.
MAX_S = 30.0
SAID_MAX = 600


ROUTE_SEQS_MAX = 64   # gemerkte (Turn-Nummer, Ziel) mit gelungener Weitergabe (note_route), älteste fallen raus

# Turn-Nummer (agent.user_turn_seq), auf die die gerade laufende Antwort von Delta antwortet. Gesetzt beim START
# der Antwort (RelayAgent.on_user_turn_completed, Nach-Entscheidung des Delta-Stroms). livekit legt die Antwort und
# ihre Werkzeug-Aufrufe als Tasks aus diesem Kontext an, sie erben den Wert; route_to liest ihn. So zählt eine
# Weitergabe für den Turn, auf den Delta antwortete, auch wenn sie erst nach dem nächsten Final landet (Blocker
# ein Agent #1168: sonst Turn 1 doppelt und Turn 2 verloren).
REPLY_SEQ: contextvars.ContextVar[int | None] = contextvars.ContextVar("vh_reply_seq", default=None)


def _seq_now(agent: Any) -> int:
    return int(getattr(agent, "user_turn_seq", 0) or 0)


def mark_reply(agent: Any) -> None:
    """Start einer Antwort von Delta: die aktuelle Turn-Nummer für diesen Kontext festhalten."""
    REPLY_SEQ.set(_seq_now(agent))


def with_reply_seq(agent: Any, fn: Callable[[], Any]) -> Any:
    """fn in einem eigenen Kontext mit festgehaltener Turn-Nummer ausführen (für generate_reply aus Timern)."""
    def _run() -> Any:
        mark_reply(agent)
        return fn()
    return contextvars.copy_context().run(_run)


def reply_seq(agent: Any) -> int | None:
    """Turn-Nummer der laufenden Antwort; None, wenn keine festgehalten ist (generate_reply ohne with_reply_seq,
    Vorab-Generierung). Nie Rückfall aufs neueste Final: das ordnete eine späte Route dem nächsten Turn zu, der
    dann verloren ging (Ilka #1168). Ohne Nummer merkt route_to nichts, solo_wake sendet: doppelt statt verloren."""
    v = REPLY_SEQ.get()
    return None if v is None else int(v)
TALKING_S = 300.0   # mehrere eigene Agenten: wer in den letzten 5 Minuten zuletzt per say sprach, ist der Haupt-Agent


def flag_on() -> bool:
    """Standard AN seit 08.12. (Inhaber: „dass die Sachen, die ich sage, an Claude weitergegeben werden, in jedem
    Fall“; damit ist Karte XXXXXXXX entschieden). Abschalten nur ausdrücklich: 0, false, off, no."""
    return os.environ.get(FLAG_ENV, "").strip().lower() not in ("0", "false", "off", "no")


def main_owner_agent(participants: Iterable[Any], is_agent: Callable[[Any], bool],
                     is_owner: Callable[[Any], bool], spoke_at: dict | None = None,
                     now: float | None = None, work_at: dict | None = None,
                     listening: Callable[[str], bool] | None = None) -> str | None:
    """Der Haupt-Agent des Konto-Inhabers (Produktentscheidung 08.12.). is_agent: nur sichtbare Agenten (der ausgeblendete
    Hausmeister eines Rechners zählt nie, Auflage #1128). Reihenfolge:
      1. genau ein eigener Agent -> dieser;
      2. mehrere: nur die, die gerade mitlesen (`listening`), falls es solche gibt (eine alte Sitzung nach einem
         Neu-Beitritt liest nicht mehr); davon genau einer -> dieser;
      3. sonst der mit der jüngsten Aktivität in den letzten TALKING_S Sekunden: say (`spoke_at`) oder
         Arbeit/Status (`work_at`);
      4. sonst der mit der jüngsten Aktivität überhaupt (Produktentscheidung 09.12.: „Es darf nichts liegen bleiben“);
      5. sonst (noch keiner hat gesprochen oder gearbeitet) der erste in der Teilnehmerliste.
    None nur ohne jeden passenden Agenten. Ob Gäste zählen, entscheidet der Aufrufer über is_owner
    (Worker: erst eigene, gibt es keinen eigenen, jeder sichtbare Agent). Zeiten im selben Takt wie `now`."""
    own = [str(getattr(p, "identity", "") or "") for p in participants if is_agent(p) and is_owner(p)]
    own = [i for i in own if i]
    if len(own) == 1:
        return own[0]
    if not own:
        return None
    if listening is not None:
        live = [i for i in own if _safe(listening, i)]
        if len(live) == 1:
            return live[0]
        if live:
            own = live
    last = {i: max(float((spoke_at or {}).get(i, -1e18)), float((work_at or {}).get(i, -1e18))) for i in own}
    if now is not None:
        recent = [(t, i) for i, t in last.items() if now - t <= TALKING_S]
        if recent:
            return max(recent)[1]
    ever = [(t, i) for i, t in last.items() if t > -1e18]
    if ever:
        return max(ever)[1]
    return own[0]


def _safe(fn: Callable[[str], bool], ident: str) -> bool:
    try:
        return bool(fn(ident))
    except Exception:  # noqa: BLE001
        return False


def sole_owner_agent(participants: Iterable[Any], is_agent: Callable[[Any], bool],
                     is_owner: Callable[[Any], bool]) -> str | None:
    """Identität des einzigen Agenten des Konto-Inhabers im Raum, sonst None. Gäste (Agent ohne Schlüssel des
    Kontos) zählen nicht mit und sind nie das Ergebnis. Zwei oder mehr eigene Agenten: None, dann entscheidet
    weiter Delta (ask_agent)."""
    own = [p for p in participants if is_agent(p) and is_owner(p)]
    if len(own) != 1:
        return None
    return str(getattr(own[0], "identity", "") or "") or None


def pick_main(participants: Iterable[Any], is_visible: Callable[[Any], bool], is_own: Callable[[Any], bool],
              *, allow_guest: bool = False, **kw: Any) -> tuple[str | None, str]:
    """Wer bekommt einen Satz der Person ohne Namen? -> (Identität, Grund) mit Grund "eigen", "gast" oder
    "kein_agent". Produktentscheidung 09.12. (solid-prime-ivory-6BB8, 6 Agenten ohne Schlüssel, 5 Sätze blieben liegen):
    „Nichts, was ich sage, darf nicht an Claude gehen.“ Erst die eigenen Agenten; gibt es keinen eigenen, jeder
    sichtbare Agent. Ein Gast liest die Sätze der Person ohnehin schon mit (addressed_to_you=false); neu ist
    nur, dass er geweckt wird.
    `allow_guest` (Auflage #1133): nur in Räumen OHNE Inhaber-Konto. Mit Konto bekäme sonst ein fremder
    Agent ohne Schlüssel jeden Satz des Inhabers als Auftrag; dort -> (None, "kein_eigener_agent")."""
    parts = list(participants)
    own = [p for p in parts if is_visible(p) and is_own(p)]
    if own:
        return main_owner_agent(parts, is_visible, is_own, **kw), "eigen"
    if not allow_guest:
        return None, "kein_eigener_agent"
    ident = main_owner_agent(parts, is_visible, lambda p: True, **kw)
    return ident, ("gast" if ident else "kein_agent")


def note(en: bool, *, said: str, dropped: int, handed: bool = False) -> str:
    """Der Zusatz am Ereignis, in der Sprache des Calls. Sagt dem Agenten, warum er das bekommt und was Delta
    schon gesagt hat."""
    said = " ".join((said or "").split())[:SAID_MAX]
    if en:
        head = "[voicehook: you are the person's own main agent in this call, so you get every finished turn of the person."
        d = f' Delta already answered aloud: "{said}"' if said else " Delta said nothing aloud."
        x = (f" {dropped} sentence(s) of Delta were discarded before speaking." if dropped else "")
        tail = (" Answer with say only if you have something to add or Delta's answer is wrong or missing; "
                "if it is a task for you, do it and report.]")
    else:
        head = ("[voicehook: Du bist der eigene Haupt-Agent der Person in diesem Call und bekommst deshalb jeden "
                "fertigen Satz der Person.")
        d = f' Delta hat darauf schon hörbar geantwortet: „{said}“' if said else " Delta hat darauf nichts gesagt."
        x = (f" {dropped} Satz/Sätze von Delta wurden vor dem Sprechen verworfen." if dropped else "")
        tail = (" Antworte nur per say, wenn du etwas beizutragen hast oder Deltas Antwort falsch ist oder fehlt; "
                "ist es ein Auftrag an dich, erledige ihn und melde dich.]")
    if handed:   # Delta hat sich zurückgehalten (zurueckhaltung.py): der Agent ist dran (Auflage #1129)
        if en:
            return head + " Delta left this turn to you and only said that you are on it. Answer with say now."
        return head + " Delta hat dir diesen Turn überlassen und nur gesagt, dass du dran bist. Antworte jetzt per say."

    return head + d + x + tail


def note_route(agent: Any, seq: int, op: str, helper: bool = False) -> None:
    """Eine GELUNGENE Weitergabe von Delta (relay.route_to, ok=True) für den Turn der Person merken, in dem sie lief
    (agent.user_turn_seq, der Worker erhöht ihn je fertigem STT-Turn). solo_wake fragt je Turn, nicht über einen
    Zähler: Delta reicht oft schon VOR dem Turn-Ende weiter (D8, Abnahme 10.12.: [delta-route] ok=True 35 ms vor
    _solo_begin), ein Zähler-Stand beim Vormerken sah diese Route als "alt" an, und der Agent bekam den Satz
    zweimal. Verworfene oder fehlgeschlagene Weitergaben rufen das nie auf: dann sendet solo_wake weiter.
    seq: Turn-Nummer beim START der Antwort (reply_seq). Eine Weitergabe an einen Helfer oder einen anderen Agenten
    deckt den Turn nicht: solo_wake zählt nur (seq, Identität) des Agenten, an den es senden würde."""
    seen = getattr(agent, "route_ok_seqs", None)
    if not isinstance(seen, set):
        seen = set()
        agent.route_ok_seqs = seen
    seen.add((int(seq), str(op or ""), bool(helper)))
    while len(seen) > ROUTE_SEQS_MAX:
        seen.discard(min(seen))


class SoloWake:
    """Zustand für höchstens einen offenen Turn. Ablauf: begin() am Turn-Ende, spoken() je gesprochener Zeile
    von Delta, agent_state() bei jedem Wechsel, take() wenn due() fällig meldet."""

    def __init__(self) -> None:
        self._p: dict | None = None
        self.sent = 0
        self.skipped_routed = 0        # Summe über den Call
        self.last_routed = False       # nur der zuletzt abgeholte Turn: hatte Delta ihn weitergereicht?

    @property
    def pending(self) -> bool:
        return self._p is not None

    def begin(self, *, turn_id: str, text: str, ident: str, routes: int, dropped: int, now: float,
              speaker_owner: bool = False, speaking: bool = False, seqs: Iterable[int] | None = None,
              routed: Iterable[tuple] = ()) -> dict | None:
        """Neuer fertiger Turn für den einen Agenten. Ist noch ein älterer offen, kommt er als fertiges
        Ergebnis zurück (nie still verworfen); der Aufrufer sendet ihn zuerst.
        seqs: die Turn-Nummern (agent.user_turn_seq) der Fragmente dieses Turns; damit prüft take() je Turn, ob
        Delta ihn an genau diesen Agenten weitergereicht hat (routed = note_route), egal ob vor oder nach begin.
        Ohne seqs gilt der alte Zähler-Vergleich (routes)."""
        old = (self.take(routes=routes, dropped=dropped, now=now, force=True, routed=routed)
               if self._p is not None else None)
        self._p = {"id": turn_id, "text": text, "ident": ident, "routes": routes, "dropped": dropped, "t0": now,
                   "seqs": frozenset(int(x) for x in seqs) if seqs is not None else None,
                   "said": [], "own": [], "spoke": speaking, "speaking": speaking, "quiet_at": None, "said_at": None,
                   "speaker_owner": speaker_owner}
        return old

    def spoken(self, text: str, now: float, own_say: bool = False) -> None:
        """Eine gesprochene Zeile im offenen Turn. own_say: es war eine say des Agenten selbst, keine Antwort
        von Delta. Sie zählt nie als Deltas Antwort (delta_spoke bleibt falsch), wird aber getrennt geführt,
        und der Ton verschiebt den Zeitpunkt wie jeder andere."""
        if self._p is not None and text:
            self._p["own" if own_say else "said"].append(" ".join(text.split()))
            self._p["spoke"], self._p["said_at"] = True, now

    def agent_state(self, *, speaking: bool, now: float) -> None:
        p = self._p
        if p is None:
            return
        if speaking:
            p["spoke"], p["speaking"], p["quiet_at"] = True, True, None
        elif p["speaking"]:
            p["speaking"], p["quiet_at"] = False, now

    def due_in(self, now: float) -> float | None:
        """Sekunden bis zur nächsten Prüfung; 0 = jetzt fällig; None = nichts offen."""
        p = self._p
        if p is None:
            return None
        hard = p["t0"] + MAX_S - now
        if hard <= 0:
            return 0.0
        if p["speaking"]:
            return hard
        last = max(p["quiet_at"] or 0.0, p["said_at"] or 0.0)
        if last:   # Delta war zu hören und ist jetzt still: kurz setzen lassen, dann raus
            return max(0.0, min(hard, last + SETTLE_S - now))
        return max(0.0, min(hard, p["t0"] + WAIT_REPLY_S - now))

    def take(self, *, routes: int, dropped: int, now: float, force: bool = False,
             routed: Iterable[tuple] = ()) -> dict | None:
        """Fälligen Turn abholen. None, wenn nichts offen oder noch nicht fällig ist ODER Delta den Turn
        inzwischen selbst weitergereicht hat (dann hat der Agent ihn schon, mit Deltas Grund)."""
        p = self._p
        if p is None:
            return None
        if not force and (self.due_in(now) or 0.0) > 0:
            return None
        if p.get("seqs") is not None:   # je Turn: gelungene Weitergabe an GENAU diesen Agenten in einem Fragment?
            hit = any(int(r[0]) in p["seqs"] and r[1] == p["ident"] and not r[2] for r in routed)
        else:
            hit = routes > p["routes"]
        self._p, self.last_routed = None, hit
        if hit:
            self.skipped_routed += 1
            return None
        self.sent += 1
        return {"id": p["id"], "ident": p["ident"], "text": p["text"], "speaker_owner": p["speaker_owner"],
                "delta_said": " ".join(p["said"])[:SAID_MAX], "delta_spoke": bool(p["said"]),
                "own_says": len(p["own"]), "delta_dropped": max(0, dropped - p["dropped"]),
                "waited_s": round(now - p["t0"], 2)}


def payload(res: dict, label: str, en: bool, handed: bool = False) -> dict:
    """Ereignis an den einen Agenten. Form wie eine Weitergabe von Delta (deltaroute.route_payload), damit
    Bridge, MCP und CLI es heute schon als "an dich, wecken" verstehen; `solo_wake` sagt strukturiert, dass es
    KEINE Entscheidung von Delta war, und was Delta gesagt hat."""
    from .deltaroute import route_payload  # noqa: PLC0415

    text = res["text"] + "\n" + note(en, said=res["delta_said"], dropped=res["delta_dropped"], handed=handed)
    out = route_payload(op=res["ident"], label=label, question=res["text"], why=None, part=[], helper=None,
                        en=en, tell=False)
    out["text"] = text
    out["speaker_owner"] = res["speaker_owner"] is True
    out["solo_wake"] = {"turn": res["id"], "delta_spoke": res["delta_spoke"], "delta_said": res["delta_said"],
                        "delta_dropped": res["delta_dropped"], "own_says": int(res.get("own_says") or 0)}
    return out
