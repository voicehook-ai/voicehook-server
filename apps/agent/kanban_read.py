"""Delta sucht im Kanban des Kontos (Produktentscheidung 06.11.2026: "Delta muss den aktuellen Status jeder Karte
und jeder Entscheidung haben", präzisiert: "dass er das als Suchtool sozusagen bedienen kann").

- `KanbanRead.block()`: Minimal-Block für Deltas Instruktionen (relay.set_kanban_context), nur Zähler
  ("Kanban: 12 offen, 3 in Arbeit, 2 warten auf dich, 4 offene Entscheidungen; Details über
  kanban_search"), keine Titel. Harte Grenze BLOCK_MAX.
- `KanbanRead.search(...)`: Suchwerkzeug `kanban_search` (delta_tools.py): Freitext über Titel, Punkte,
  Wortlaut, Stand, Agent und Entscheidungsfrage, Filter state/agent/kind, limit; nr = Detail einer Karte.
  Ranking: Wortübereinstimmung, bei Gleichstand das zuletzt Geänderte zuerst (kein Embedding).

Nur lesen: kanban_store.list_cards / get_card / events / open_decisions, als Actor delta_voice
(RIGHTS "list"). Rechte bleiben wie #849: anlegen über task_propose, sonst nichts.
Gast-Schutz: was Delta spricht, hören alle. Hört ein Gast zu (kanban_delta.kanban_muted, dieselbe Prüfung
wie die Ansagen), sagt der Block "keine Inhalte nennen" und das Werkzeug lehnt ab. Ohne Konto: Block leer.
Logs nur Metadaten (Anzahlen), nie Suchtext, Titel oder Fragen. Reine Logik ohne livekit-Import.

Verwaiste Karten (Markierung `verwaist`, kanban_store.orphan_check: Zuständiger seit stale_s() ohne
Lebenszeichen) zählen nicht in den Block und fallen aus den Suchtreffern; beides nennt die Anzahl
("N verwaiste Karten ausgeblendet", keine stillen Filter). Sichtbar bleiben sie mit state "alle", mit dem
Suchwort "verwaist" bzw. "orphaned", über nr und im Board.

Ereignisschleife (Prod-Log "event loop blocked ... kanban_store.py in _all", 277-394 ms bei ~1900
Karten): mit laufender Schleife liest `block()` den Store nie selbst, sondern nimmt die zuletzt im Thread
geladenen Zähler (`refresh()`, asyncio.to_thread) und stößt bei Bedarf ein Nachladen an; Gast- und
Sprachprüfung laufen trotzdem bei jedem Aufruf frisch. `asearch()` ist die Werkzeug-Variante von
`search()`, deren Store-Teil im Thread läuft. Ohne laufende Schleife (Skripte, Tests) liest `block()`
wie bisher direkt.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import os
import re
import time
from collections.abc import Callable
from typing import Any

from .decisions import _STOP
from .kanban_delta import DEFAULT_LABELS, state_labels

logger = logging.getLogger("voicehook.kanban_read")

FLAG = "VOICEHOOK_DELTA_KANBAN_READ"
BLOCK_MAX = 400           # harte Grenze des Kontextblocks (Zeichen), nur Zähler
TITLE_MAX = 80
QUESTION_MAX = 90
LIMIT = 5                 # Treffer je Suche (Standard)
LIMIT_MAX = 15
READ_MAX = 1800           # Länge einer Werkzeug-Antwort
EVENTS_N = 4              # letzte Verlaufszeilen bei nr
CACHE_S = 2.0             # Block höchstens so oft neu aus dem Store (Instruktionen werden oft gebaut)

STATES = ("offen", "beauftragt", "in_arbeit", "wartet", "fertig", "alle")
KINDS = ("karte", "entscheidung", "alle")
DELTA = {"kind": "delta_voice", "key": "delta", "label": "Delta", "via": "voice"}

GUEST_LINE = ("Das Kanban bespreche ich nur, wenn du allein mit deinen Agenten bist.",
              "I only discuss the task board when you are alone with your agents.")
NO_ACCOUNT = ("Kein Konto verbunden.", "No account connected.")

_TOK = re.compile(r"[\wäöüß]+")
ORPHAN_WORDS = frozenset({"verwaist", "verwaiste", "verwaisten", "orphan", "orphaned"})


def _orphaned(card: dict) -> bool:
    return "verwaist" in (card.get("marks") or [])


def _hidden_line(n: int, en: bool) -> str:
    """Zählzeile für ausgeblendete verwaiste Karten (keine stillen Filter, Audit 10.11.)."""
    if en:
        return f"{n} orphaned card{'s' if n != 1 else ''} hidden (kanban_search state alle shows them)"
    return f"{n} verwaiste Karte{'n' if n != 1 else ''} ausgeblendet (kanban_search state alle zeigt sie)"


def enabled() -> bool:
    """Standard an; VOICEHOOK_DELTA_KANBAN_READ=0 schaltet Block und Werkzeug aus."""
    return os.environ.get(FLAG, "").strip().lower() not in ("0", "false", "off", "aus")


def _cut(text: object, n: int) -> str:
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def tokens(text: object) -> set[str]:
    """Suchwörter: klein, ab 2 Zeichen, ohne Füllwörter; Bindestrich trennt ("Brave-Suche" -> brave, suche)."""
    return {t for t in _TOK.findall(str(text or "").lower()) if len(t) >= 2 and t not in _STOP}


def _hit(q: str, doc: set[str]) -> bool:
    if q in doc:
        return True
    if len(q) < 4:
        return False
    return any(len(t) >= 4 and (t.startswith(q) or q.startswith(t)) for t in doc)


def score(query: set[str], doc: set[str]) -> int:
    return sum(1 for q in query if _hit(q, doc))


def _active(card: dict) -> bool:
    return card.get("state") != "beendet" and "verworfen" not in (card.get("marks") or [])


def _who(card: dict) -> str:
    a = card.get("assignee")
    if isinstance(a, dict):
        return str(a.get("label") or a.get("key") or "")
    return str(a or "")


def _picker(card: dict) -> str:
    p = card.get("picked")
    return str(p.get("label") or p.get("key") or "") if isinstance(p, dict) else ""


def _ts(card: dict) -> float:
    try:
        return float(card.get("updated_at") or 0)
    except (TypeError, ValueError):
        return 0.0


def _card_text(c: dict) -> str:
    parts = [c.get("title"), _who(c), _picker(c)]
    a = c.get("assignee")
    if isinstance(a, dict):
        parts.append(a.get("key"))
    parts += [p.get("text") for p in c.get("points") or [] if isinstance(p, dict)]
    src = c.get("source")
    if isinstance(src, dict):
        parts.append(src.get("wording"))
    parts += [o.get("wording") for o in c.get("orders") or [] if isinstance(o, dict)]
    last = c.get("last")
    if isinstance(last, dict):
        parts.append(last.get("text"))
    parts += [d.get("question") for d in c.get("decisions") or [] if isinstance(d, dict)]
    return " ".join(str(p) for p in parts if p)


def _agent_match(agent: str, *names: object) -> bool:
    a = " ".join(agent.lower().split())
    return bool(a) and any(a in " ".join(str(n or "").lower().split()) for n in names)


def _state_ok(card: dict, state: str) -> bool:
    if state == "alle":
        return True
    if state == "offen":
        return card.get("state") != "beendet"
    if state == "fertig":
        return card.get("state") == "beendet"
    return card.get("state") == state


def _open_dec(card: dict) -> dict | None:
    for d in card.get("decisions") or []:
        if isinstance(d, dict) and d.get("state") in ("open", "unseen") and d.get("card_type", "decision") != "done":
            return d
    return None


class KanbanRead:
    """`store` = kanban_store (bzw. Fake), `account()` = Konto des Raums, `guest()` = hört außer dem
    Inhaber und seinen Agenten jemand zu (fail-closed: Fehler zählt als Gast)."""

    def __init__(self, *, store: Any, account: Callable[[], str | None], guest: Callable[[], bool],
                 en: Callable[[], bool] = lambda: False, room: str | None = None,
                 clock: Callable[[], float] = time.monotonic, on_change: Callable[[], Any] | None = None) -> None:
        self.store = store
        self.account = account
        self.guest = guest
        self.en = en
        self.room = room
        self.clock = clock
        # Worker: handlers.kanban_changed. Ein refresh, der andere Zähler bringt (auch Änderungen aus einem
        # anderen Prozess, Server/MCP: subscribe ist nur prozessintern), schiebt danach Deltas Kontext nach.
        self.on_change = on_change
        self._stats: tuple[float, str, dict] | None = None   # (Zeit, Konto, Zähler) aus _counts
        self._stale = True
        self._task: asyncio.Task | None = None
        self._gen = 0    # Generation je refresh (Startreihenfolge)
        self._wgen = 0   # Generation des geschriebenen Stands: ein älterer Lauf überschreibt nie einen neueren
        self._push_due = False   # nach invalidate schiebt der Ereignispfad selbst (worker _go): kein zweiter Push

    # ---- Daten ----
    def _guest(self) -> bool:
        try:
            return bool(self.guest())
        except Exception:  # noqa: BLE001
            return True

    def _cards(self, acc: str) -> list[dict]:
        fn = getattr(self.store, "list_cards", None)
        if not callable(fn):
            return []
        try:
            return [c for c in (fn(acc, DELTA, "all") or []) if isinstance(c, dict)]
        except Exception as e:  # noqa: BLE001
            logger.warning("[kanban-read] list_cards: %s", type(e).__name__)
            return []

    def _decisions(self, acc: str) -> list[dict]:
        fn = getattr(self.store, "open_decisions", None)
        if not callable(fn):
            return []
        try:
            return [d for d in (fn(acc) or []) if isinstance(d, dict)]
        except Exception as e:  # noqa: BLE001
            logger.warning("[kanban-read] open_decisions: %s", type(e).__name__)
            return []

    def _label(self, labels: dict, state: str) -> str:
        return labels.get(state, DEFAULT_LABELS.get(state, (state, state)))[1 if self.en() else 0]

    def invalidate(self) -> None:
        """Kanban- oder Raumänderung: nächster block() bzw. refresh() liest neu. Der Worker schiebt danach
        selbst (refresh(notify=False) + kanban_changed); bis dahin ruft ein Nachladen aus block() kein
        on_change (sonst zwei Pushes, im Live-Modus ein zusätzlicher stiller System-Turn)."""
        self._stale = True
        self._push_due = True

    # ---- Kontextblock: nur Zähler ----
    def _counts(self, acc: str) -> dict:
        """Zähler aus dem Store (teuer: alle Karten des Kontos); mit laufender Schleife nur im Thread."""
        n = {"beauftragt": 0, "in_arbeit": 0, "wartet": 0, "verwaist": 0}
        for c in self._cards(acc):
            if not _active(c):
                continue
            if _orphaned(c):
                n["verwaist"] += 1
            elif c.get("state") in n:
                n[c["state"]] += 1
        n["decisions"] = len(self._decisions(acc))
        return n

    async def refresh(self, *, notify: bool = True) -> bool:
        """Zähler im Thread neu laden. True = Stand geändert (auch erster Stand); mit `notify` ruft das
        danach on_change (Worker: kanban_changed), damit Deltas Kontext nachzieht. Der Worker-Pfad nach
        einem Kanban-Ereignis ruft kanban_changed selbst und nimmt notify=False."""
        try:
            return await self._refresh(notify)
        finally:
            if not notify:   # Ereignispfad: dessen Push folgt jetzt, danach gilt on_change wieder
                self._push_due = False

    async def _refresh(self, notify: bool) -> bool:
        acc = self.account()
        if not acc:
            return False
        self._gen += 1
        gen = self._gen
        self._stale = False
        stats = await asyncio.to_thread(self._counts, acc)
        if gen < self._wgen:   # ein später gestarteter Lauf hat schon geschrieben: dieser Stand ist älter
            return False
        self._wgen = gen
        old = self._stats
        self._stats = (self.clock(), acc, stats)
        changed = old is None or old[1] != acc or old[2] != stats
        if changed and notify and not self._push_due and self.on_change is not None:
            try:
                res = self.on_change()
                if inspect.isawaitable(res):
                    await res
            except Exception as e:  # noqa: BLE001
                logger.warning("[kanban-read] on_change: %s", type(e).__name__)
        return changed

    def bind(self) -> asyncio.Task | None:
        """Konto gebunden (Kaltstart): sofort im Thread laden, nach Abschluss Kontext nachschieben (on_change),
        statt bis zum ersten Kanban-Ereignis ohne Kanban-Zeile zu bleiben."""
        self._push_due = False
        with contextlib.suppress(RuntimeError):
            self._task = asyncio.get_running_loop().create_task(self.refresh())
        return self._task

    def _refresh_later(self) -> None:
        if self._task is not None and not self._task.done():
            return
        with contextlib.suppress(RuntimeError):
            self._task = asyncio.get_running_loop().create_task(self.refresh())

    def block(self) -> str:
        acc = self.account()
        if not acc:
            return ""
        guest, en = self._guest(), self.en()
        st = self._stats if self._stats is not None and self._stats[1] == acc else None
        fresh = st is not None and not self._stale and self.clock() - st[0] < CACHE_S
        if not fresh:
            try:
                asyncio.get_running_loop()
            except RuntimeError:          # keine Schleife (Skript, Test): direkt lesen
                self._stale = False
                st = (self.clock(), acc, self._counts(acc))
                self._stats = st
            else:                         # Schleife läuft: nie hier lesen, im Thread nachladen
                self._refresh_later()
        if st is None:
            return ""
        return self._text(st[2], guest=guest, en=en)[:BLOCK_MAX]

    def _text(self, n: dict, *, guest: bool, en: bool) -> str:
        decs, orphans = n["decisions"], n["verwaist"]
        if not (n["beauftragt"] or n["in_arbeit"] or n["wartet"] or decs or orphans):
            return ""
        hidden = f" {_hidden_line(orphans, en)}." if orphans else ""
        if en:
            text = (f"Task board: {n['beauftragt']} open, {n['in_arbeit']} in progress, {n['wartet']} waiting for "
                    f"you, {decs} open decisions; details via kanban_search.{hidden}")
            text += (" Someone besides the owner and their agents is listening: name no card contents."
                     if guest else " Name card numbers only when asked.")
            return text
        text = (f"Kanban: {n['beauftragt']} offen, {n['in_arbeit']} in Arbeit, {n['wartet']} warten auf dich, "
                f"{decs} offene Entscheidungen; Details über kanban_search.{hidden}")
        text += (" Außer dem Inhaber und seinen Agenten hört jemand mit: keine Karteninhalte nennen."
                 if guest else " Kartennummern nur auf Nachfrage nennen.")
        return text

    # ---- Werkzeug kanban_search ----
    def _gate(self) -> tuple[str | None, bool, str]:
        """Konto, Sprache und Gast-Prüfung (billig, auf der Schleife); Text = sofortige Antwort."""
        en = self.en()
        acc = self.account()
        if not acc:
            logger.info("[kanban-read] search result=no_account")
            return None, en, NO_ACCOUNT[1 if en else 0]
        if self._guest():
            logger.info("[kanban-read] search result=guest")
            return None, en, GUEST_LINE[1 if en else 0]
        return acc, en, ""

    def search(self, query: str | None = None, *, state: str | None = None, agent: str | None = None,
               nr: int | None = None, kind: str | None = None, limit: int | None = None) -> str:
        acc, en, early = self._gate()
        if acc is None:
            return early
        return self._search(acc, en, query, state=state, agent=agent, nr=nr, kind=kind, limit=limit)

    async def asearch(self, query: str | None = None, *, state: str | None = None, agent: str | None = None,
                      nr: int | None = None, kind: str | None = None, limit: int | None = None) -> str:
        """Wie search(), Store-Teil im Thread (Werkzeug kanban_search, Ereignisschleife frei)."""
        acc, en, early = self._gate()
        if acc is None:
            return early
        return await asyncio.to_thread(self._search, acc, en, query, state=state, agent=agent, nr=nr,
                                       kind=kind, limit=limit)

    def _search(self, acc: str, en: bool, query: str | None, *, state: str | None, agent: str | None,
                nr: int | None, kind: str | None, limit: int | None) -> str:
        if nr is not None:
            return self._read_card(acc, int(nr), en)
        q = tokens(query)
        # verwaiste Karten nur auf Anfrage: state "alle" ausdrücklich oder Suchwort verwaist/orphaned
        asked = q & ORPHAN_WORDS
        with_orphans = state == "alle" or bool(asked)
        q -= ORPHAN_WORDS   # das Suchwort selbst wählt nur die verwaisten Karten aus, es muss nicht im Text stehen
        hidden = 0
        st = state if state in STATES else ("alle" if q else "offen")
        knd = kind if kind in KINDS else "alle"
        lim = max(1, min(int(limit or LIMIT), LIMIT_MAX))
        labels = state_labels(self.store)
        hits: list[tuple[int, float, str]] = []
        n_cards = n_decs = 0
        if knd in ("karte", "alle"):
            for c in self._cards(acc):
                if "verworfen" in (c.get("marks") or []) or not _state_ok(c, st):
                    continue
                if agent and not _agent_match(agent, _who(c), _picker(c), (c.get("assignee") or {}).get("key")
                                              if isinstance(c.get("assignee"), dict) else ""):
                    continue
                if asked and not _orphaned(c):
                    continue
                s = score(q, tokens(_card_text(c))) if q else 0
                if q and not s:
                    continue
                if _orphaned(c) and not with_orphans:   # gezählt nur, was die Suche sonst getroffen hätte
                    hidden += 1
                    continue
                n_cards += 1
                hits.append((s, _ts(c), self._card_line(c, labels, en)))
        if knd in ("entscheidung", "alle") and st in ("offen", "wartet", "alle") and not asked:
            for d in self._decisions(acc):
                if agent and not _agent_match(agent, d.get("asked_by")):
                    continue
                s = score(q, tokens(f"{d.get('question')} {d.get('asked_by') or ''}")) if q else 0
                if q and not s:
                    continue
                n_decs += 1
                hits.append((s, float(d.get("created") or 0), self._dec_line(d, en)))
        logger.info("[kanban-read] search q=%d state=%s kind=%s agent=%s cards=%d decisions=%d verwaist_aus=%d",
                    len(q), st, knd, "ja" if agent else "nein", n_cards, n_decs, hidden)
        end = f"; {_hidden_line(hidden, en)}." if hidden else "."
        if not hits:
            return ("Nothing found on the task board" if en else "Im Kanban nichts gefunden") + end
        hits.sort(key=lambda h: (h[0], h[1]), reverse=True)
        total = len(hits)
        head = (f"{total} hits, best first: " if en else f"{total} Treffer, beste zuerst: ") if total > 1 else ""
        # Längendeckel READ_MAX (Kosten): Treffer, die nicht mehr passen, zählen zu "weitere", statt dass
        # _cut das Ende (samt Hinweis) abschneidet (Audit "Stille Caps" 10.11.)
        shown: list[str] = []
        for h in hits[:lim]:
            rest = total - len(shown) - 1
            tail = (f"; {rest} more" if en else f"; {rest} weitere") if rest > 0 else ""
            if shown and len(head + "; ".join([*shown, h[2]]) + tail + end) > READ_MAX:
                break
            shown.append(h[2])
        rest = total - len(shown)
        more = ((f"; {rest} more" if en else f"; {rest} weitere") if rest > 0 else "")
        if rest > 0 and len(shown) < min(lim, total):
            logger.info("[kanban-read] search cut read_max=%d shown=%d more=%d", READ_MAX, len(shown), rest)
        body = _cut(head + "; ".join(shown), READ_MAX - len(more) - len(end))
        return body + more + end

    def _card_line(self, c: dict, labels: dict, en: bool) -> str:
        parts = [f"Nr {c.get('nr')}: {_cut(c.get('title'), TITLE_MAX)}", self._label(labels, str(c.get("state")))]
        who = _who(c) or _picker(c)
        parts.append((("assignee " if en else "zuständig ") + _cut(who, 30)) if who else
                     ("no assignee" if en else "niemand zuständig"))
        if "verwaist" in (c.get("marks") or []):
            parts.append("orphaned" if en else "verwaist")
        d = _open_dec(c)
        if d:
            parts.append(("open decision: " if en else "offene Entscheidung: ") + _cut(d.get("question"), 60))
        return " | ".join(parts)

    def _dec_line(self, d: dict, en: bool) -> str:
        st = {"open": ("offen", "open"), "unseen": ("noch nicht gesehen", "not seen yet")}.get(
            str(d.get("state")), (str(d.get("state")), str(d.get("state"))))[1 if en else 0]
        card = (f", card Nr {d['card_nr']}" if en else f", Karte Nr {d['card_nr']}") if d.get("card_nr") else ""
        return (("Decision: " if en else "Entscheidung: ") + _cut(d.get("question"), QUESTION_MAX)
                + f" | {st}{card}")

    def _read_card(self, acc: str, nr: int, en: bool) -> str:
        fn = getattr(self.store, "get_card", None)
        card = None
        if callable(fn):
            try:
                card = fn(acc, nr)
            except Exception as e:  # noqa: BLE001
                logger.info("[kanban-read] search nr result=%s", getattr(e, "error", None) or type(e).__name__)
        if not isinstance(card, dict):
            return f"There is no card {nr}." if en else f"Karte {nr} gibt es nicht."
        labels = state_labels(self.store)
        out = [f"Nr {nr}: {_cut(card.get('title'), 200)}.",
               ("State: " if en else "Zustand: ") + self._label(labels, str(card.get("state"))) + "."]
        if "verworfen" in (card.get("marks") or []):
            out.append("Discarded." if en else "Verworfen.")
        who = _who(card)
        out.append((f"Assignee: {who}." if en else f"Zuständig: {who}.") if who else
                   ("No assignee." if en else "Noch niemand zuständig."))
        if card.get("eta"):
            out.append(("Estimate: " if en else "Schätzung: ") + _cut(card["eta"], 40) + ".")
        last = card.get("last")
        if isinstance(last, dict) and last.get("text"):
            out.append(("Latest: " if en else "Stand: ") + _cut(last["text"], 200))
        pts = [p for p in card.get("points") or [] if isinstance(p, dict)]
        if pts:
            done = sum(1 for p in pts if p.get("done"))
            items = "; ".join(("[x] " if p.get("done") else "[ ] ") + _cut(p.get("text"), 80) for p in pts[:6])
            more = f" (+{len(pts) - 6})" if len(pts) > 6 else ""
            out.append((f"Points {done}/{len(pts)} done: " if en else f"Punkte {done} von {len(pts)} erledigt: ")
                       + items + more + ".")
        decs = [d for d in card.get("decisions") or [] if isinstance(d, dict)]
        if decs:
            out.append(("Decisions: " if en else "Entscheidungen: ") + "; ".join(
                f"{_cut(d.get('question'), 80)} ({d.get('state')})" for d in decs[:3])
                + (f" (+{len(decs) - 3})" if len(decs) > 3 else "") + ".")
        proof = card.get("proof")
        if isinstance(proof, dict) and proof.get("value"):
            out.append(("Proof: " if en else "Beleg: ") + f"{proof.get('kind')} {_cut(proof['value'], 120)}.")
        evs = self._events(acc, nr)
        if evs:
            lines = []
            for e in evs[-EVENTS_N:]:
                to = e.get("to_state")
                bit = str(e.get("action") or "")
                if to:
                    bit += " -> " + self._label(labels, str(to))
                if e.get("actor_label"):
                    bit += f" ({_cut(e['actor_label'], 30)})"
                if e.get("note") and e.get("action") in ("update", "activity", "done", "state", "point_add"):
                    bit += ": " + _cut(e["note"], 80)
                lines.append(bit)
            older = len(evs) - len(lines)
            out.append(("Last history: " if en else "Letzter Verlauf: ") + "; ".join(lines)
                       + ((f" ({older} earlier)" if en else f" ({older} ältere)") if older > 0 else "") + ".")
        logger.info("[kanban-read] search nr result=ok points=%d events=%d", len(pts), len(evs))
        return _cut(" ".join(out), READ_MAX)

    def _events(self, acc: str, nr: int) -> list[dict]:
        fn = getattr(self.store, "events", None)
        if not callable(fn):
            return []
        try:
            return [e for e in (fn(acc, nr) or []) if isinstance(e, dict)]
        except Exception as e:  # noqa: BLE001
            logger.warning("[kanban-read] events: %s", type(e).__name__)
            return []
