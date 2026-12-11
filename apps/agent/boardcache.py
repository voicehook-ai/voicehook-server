"""Letzter Stand von Board und Aktivitäts-Feed je Operator (Produktentscheidung 08.10.2026).

operator.status und operator.activity gehen an alle im Raum, LiveKit hält aber nichts
vor: ein Browser, der später beitritt oder neu lädt, sah Statusboard und Log erst beim
nächsten Update des Agenten. Der Worker merkt sich je Absender und Topic das letzte
Paket und schickt es einem neu beigetretenen Menschen erneut, NUR an ihn
(destination_identities). Zusatzfelder: `op` (ursprünglicher Absender), `age_s`
(Alter beim Erneut-Senden), `replay: true` (Browser: kein Chip-Puls).

Neustart (Vorfall 19.10., Deploy): der Stand wird nach jeder Änderung in callstate.py
gespiegelt (to_dict, der Worker schreibt verzögert) und ein neuer Worker im laufenden Call
lädt ihn (load_dict). Geht ein Operator (Bridge verbindet nach einem HTTP-Neustart neu), wird
sein Stand nicht mehr ausgespielt, aber GONE_KEEP_S lang aufgehoben: kommt dieselbe Identität
zurück, gilt er wieder (Haupt- und Helfer-Boards, Feed).

Letzte echte Änderung (Produktentscheidung 20.10.): je Paket zusätzlich der Zeitpunkt, an dem sich sein Inhalt
(Board ohne `faq` und `meta`, dazu `state`) zuletzt geändert hat. Die CLI wiederholt den Zustand alle 10 Min.;
eine Wiederholung mit gleichem Inhalt setzt nur die Ankunft neu. Das Erneut-Senden trägt dann
`chg_age_s` (Alter der letzten Änderung, fehlt = gleich `age_s`); Sortieren und Abblenden im
Statusboard rechnen damit statt mit der letzten Wiederholung. Gleiches gilt für operator.activity
(Schnappschuss der letzten Zeilen): `chg_age_s` = Alter der letzten neuen Zeile, damit eine Session,
die nur Zeilen schreibt, nach einem Reload nicht als frisch gilt.

Board-Hygiene (Produktentscheidung 26.10.2026): jeder Eintrag (doing, open[], done[]) darf `ttl_s` tragen
(meta.<doing|open|done>[i].ttl_s, Sekunden ab dem ersten Auftauchen genau dieses Eintrags im Board
dieses Absenders; optional, kein Default, keine Obergrenze). Abgelaufen = ausgeblendet: der Cache
merkt das Roh-Paket, liefert das bereinigte Paket beim Erneut-Senden und gibt über `sweep()` bzw. den
Rückgabewert von `note()` Korrekturpakete heraus (der Worker sendet sie als replay-Paket an die
Menschen und füttert sie Deltas Sicht). Ein Eintrag bleibt ausgeblendet, solange der Absender ihn
unverändert weiterschickt (die CLI wiederholt das Board alle 10 Min.). Endet die Session eines
Agenten oder Helfers (`end()`, Paket operator.leave bzw. abgelaufener Helfer-Zugang), fällt sein Board
samt Korrekturpaketen weg. Der Stand der ttl-Uhren überlebt keinen Worker-Neustart (sie starten neu).
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

TOPICS = ("operator.status", "operator.activity")
CARD_TOPIC = "operator.card"   # show (cards.py): die letzten CARDS_MAX Karten des Calls
CARDS_MAX = 20
MAX_BYTES = 14_000   # unter der Grenze eines zuverlässigen Datenpakets
GONE_KEEP_S = 1800.0  # Stand eines gegangenen Operators so lange für seine Rückkehr aufheben
# kein sichtbarer Inhalt (Änderungszeit); meta = Kontext und Folgefragen je Eintrag (entrymeta.py)
_VOLATILE = ("faq", "meta", "op", "age_s", "chg_age_s", "replay")


def _content(obj: dict) -> str:
    return json.dumps({k: v for k, v in obj.items() if k not in _VOLATILE}, sort_keys=True, ensure_ascii=False)


class BoardCache:
    def __init__(self, clock: Callable[[], float] = time.monotonic,
                 wall: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._wall = wall
        # (Absender, Topic) -> (Paket, Ankunft, letzte inhaltliche Änderung)
        self._last: dict[tuple[str, str], tuple[dict, float, float]] = {}
        self._cards: list[tuple[str, dict, float]] = []   # (Absender, Karte, Ankunft), älteste zuerst
        # gegangene Operatoren: Identität -> (Zeitpunkt des Gehens, {topic: (obj, at, chg)})
        self._gone: dict[str, tuple[float, dict[str, tuple[dict, float, float]]]] = {}
        self.on_change: Callable[[], object] | None = None   # Worker: callstate verzögert schreiben
        # ttl_s je Eintrag (Board-Hygiene): Schlüssel wie _last -> {raw, first, dead}
        self._ttl: dict[tuple[str, str], dict] = {}

    def _put(self, key: tuple[str, str], obj: dict) -> None:
        now, prev = self._clock(), self._last.get(key)
        chg = prev[2] if prev and _content(prev[0]) == _content(obj) else now
        self._last[key] = (obj, now, chg)

    def _changed(self) -> None:
        cb = self.on_change
        if callable(cb):
            try:
                cb()
            except Exception as e:  # noqa: BLE001
                logger.warning("[boardcache] on_change: %s", type(e).__name__)

    def note(self, topic: str, sender: str | None, data: bytes) -> tuple[str, str, dict] | None:
        """Paket eines Operators merken (ersetzt das vorige desselben Topics; Karten: Ring
        der letzten CARDS_MAX, gleiche id ersetzt). -> Korrekturpaket (Sender, Topic, Bereinigtes), wenn das
        Paket abgelaufene Einträge (ttl_s) trug, sonst None."""
        if (topic not in TOPICS and topic != CARD_TOPIC) or not sender:
            return None
        try:
            obj = json.loads(data)
        except (ValueError, TypeError):
            return None
        if not isinstance(obj, dict):
            return None
        if topic == CARD_TOPIC:
            cid = obj.get("id")
            self._cards = [c for c in self._cards if c[1].get("id") != cid][-(CARDS_MAX - 1):]
            self._cards.append((sender, obj, self._clock()))
            self._changed()
            return
        if topic == "operator.status" and "sub" in obj:
            # Helfer-Board (sub, Produktentscheidung 19.10.): eigener Platz je (Absender, sub), ersetzt nie
            # das Haupt-Board; leer (kein doing/open/done) entfernt es
            from .board import board_state, board_sub, normalize_board  # noqa: PLC0415

            sub = board_sub(obj)
            if not sub:
                return
            key = (sender, f"{topic}#{sub}")
            self._drop_same_helper(key)
            raw = obj
            obj = self._ttl_apply(key, raw)
            # mit Zustand (CLI 0.19.0) bleibt das Paket, auch ohne Board-Inhalt (Pille)
            if normalize_board({k: v for k, v in obj.items() if k != "faq"}) is None \
                    and board_state(obj) is None:
                self._last.pop(key, None)
                self._ttl.pop(key, None)
            else:
                self._put(key, obj)
            self._changed()
            return self._correction(key, raw, obj)
        if topic == "operator.status":
            raw = obj
            obj = self._ttl_apply((sender, topic), raw)
            self._put((sender, topic), obj)
            self._changed()
            return self._correction((sender, topic), raw, obj)
        self._put((sender, topic), obj)
        self._changed()
        return None

    # ---- ttl_s je Eintrag (Board-Hygiene) --------------------------------- #
    @staticmethod
    def _norm(x: object) -> str:
        return " ".join(str(x or "").split())

    def _ttl_entries(self, obj: dict) -> dict[tuple[str, str], tuple[str, int | None, float | None]]:
        """Einträge eines Roh-Pakets -> {(kind, Text): (kind, Index, ttl_s)}; Index None bei doing."""
        meta = obj.get("meta") if isinstance(obj.get("meta"), dict) else {}

        def ttl_of(m: object) -> float | None:
            v = m.get("ttl_s") if isinstance(m, dict) else None
            return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None

        out: dict = {}
        doing = self._norm(obj.get("doing", obj.get("text", "")))
        if doing:
            out[("doing", doing)] = ("doing", None, ttl_of(meta.get("doing")))
        for kind in ("open", "done"):
            lst = obj.get(kind) if isinstance(obj.get(kind), list) else []
            ms = meta.get(kind) if isinstance(meta.get(kind), list) else []
            for i, x in enumerate(lst):
                t = self._norm(x)
                if t:
                    out.setdefault((kind, t), (kind, i, ttl_of(ms[i] if i < len(ms) else None)))
        return out

    def _ttl_apply(self, key: tuple[str, str], raw: dict) -> dict:
        """Roh-Paket merken, Uhren fortschreiben, bereinigtes Paket (ohne abgelaufene Einträge) liefern.
        Hat kein Eintrag ttl_s, bleibt das Paket unverändert und es wird nichts gemerkt."""
        entries = self._ttl_entries(raw)
        if not any(v[2] for v in entries.values()):
            self._ttl.pop(key, None)
            return raw
        now = self._clock()
        old = self._ttl.get(key) or {"first": {}, "dead": set()}
        first = {k: old["first"].get(k, now) for k in entries}
        dead = {k for k in old["dead"] if k in entries and entries[k][2]}
        for k, (_kind, _i, ttl) in entries.items():
            if ttl and now - first[k] >= ttl:
                dead.add(k)
        self._ttl[key] = {"raw": raw, "first": first, "dead": dead}
        return self._prune(raw, entries, dead)

    @staticmethod
    def _prune(raw: dict, entries: dict, dead: set) -> dict:
        if not dead:
            return raw
        out = dict(raw)
        meta = dict(raw["meta"]) if isinstance(raw.get("meta"), dict) else None
        if ("doing", BoardCache._norm(raw.get("doing", raw.get("text", "")))) in dead:
            out["doing"] = ""
            out.pop("text", None)
            if meta is not None:
                meta.pop("doing", None)
        for kind in ("open", "done"):
            lst = raw.get(kind)
            if not isinstance(lst, list):
                continue
            drop = {i for (k, _t), (kk, i, _ttl) in entries.items() if (k, _t) in dead and kk == kind}
            if not drop:
                continue
            out[kind] = [x for i, x in enumerate(lst) if i not in drop]
            ms = meta.get(kind) if meta is not None else None
            if isinstance(ms, list):
                meta[kind] = [m for i, m in enumerate(ms) if i not in drop]
        if meta is not None:
            out["meta"] = meta
        return out

    def _correction(self, key: tuple[str, str], raw: dict, obj: dict) -> tuple[str, str, dict] | None:
        """Hat das Roh-Paket abgelaufene Einträge getragen, geht das bereinigte als Korrektur zurück
        (Sender, Topic, Paket): der Browser hat das Roh-Paket schon direkt vom Agenten bekommen."""
        return (key[0], key[1].split("#", 1)[0], obj) if obj is not raw else None

    def sweep(self) -> list[tuple[str, str, dict]]:
        """Abgelaufene Einträge ausblenden (Takt des Workers). -> Korrekturpakete (Sender, Topic, Paket),
        höchstens eins je Board; ein Board ohne Inhalt fällt aus dem Cache (leeres Paket als Korrektur)."""
        from .board import board_state, normalize_board  # noqa: PLC0415

        out = []
        for key in list(self._ttl):
            cur = self._last.get(key)
            if cur is None:
                continue
            st = self._ttl[key]
            now = self._clock()
            entries = self._ttl_entries(st["raw"])
            dead = set(st["dead"])
            for k, (_kind, _i, ttl) in entries.items():
                if ttl and k not in dead and now - st["first"].get(k, now) >= ttl:
                    dead.add(k)
            if dead == st["dead"]:
                continue
            st["dead"] = dead
            pruned = self._prune(st["raw"], entries, dead)
            sub = key[1].split("#", 1)[1] if "#" in key[1] else None
            if sub is not None and normalize_board({k: v for k, v in pruned.items() if k != "faq"}) is None \
                    and board_state(pruned) is None:
                self._last.pop(key, None)
                self._ttl.pop(key, None)
            else:
                self._last[key] = (pruned, cur[1], now)
            out.append((key[0], key[1].split("#", 1)[0], pruned))
        if out:
            self._changed()
        return out

    def end(self, sender: str | None, sub: str | None = None) -> list[tuple[str, str, dict]]:
        """Session-Ende eines Agenten (`sub` None: sein Haupt-Board und alle seine Helfer-Boards) oder
        eines einzelnen Helfers: der Stand fällt aus Cache, Rückkehr-Ablage und ttl-Uhren. -> leere
        Pakete (Sender, Topic, Paket), die die Seite und Delta das Board räumen lassen. Feed-Zeilen
        bleiben (das Log ist Verlauf)."""
        if not sender:
            return []
        from .helpers import helper_ident  # noqa: PLC0415

        me = helper_ident(sub) if sub else None

        def hit(topic: str) -> bool:
            if me is None:
                return topic.startswith("operator.status")
            return topic.startswith("operator.status#") and helper_ident(topic.split("#", 1)[1]) == me

        out: list[tuple[str, str, dict]] = []
        cleared: set[str] = set()
        for key in [k for k in self._last if k[0] == sender and hit(k[1])]:
            self._last.pop(key, None)
            cleared.add(key[1])
        for key in [k for k in self._ttl if k[0] == sender and hit(k[1])]:
            self._ttl.pop(key, None)
        gone = self._gone.get(sender)
        if gone:
            for t in [t for t in gone[1] if hit(t)]:
                gone[1].pop(t, None)
                cleared.add(t)
        for t in sorted(cleared):
            pkt: dict = {"doing": "", "open": [], "done": []}
            if "#" in t:
                pkt["sub"] = t.split("#", 1)[1]
            out.append((sender, "operator.status", pkt))
        if out:
            self._changed()
        return out

    def correction_payload(self, sender: str, obj: dict, topic: str = "operator.status") -> bytes:
        """Korrekturpaket für die Menschen: wie replay(), mit op, age_s und replay (kein Chip-Puls)."""
        at = self._last.get((sender, topic))
        age = round(max(0.0, self._clock() - at[1]), 1) if at else 0.0
        return json.dumps({**obj, "op": sender, "age_s": age, "replay": True}, ensure_ascii=False).encode("utf-8")

    def _drop_same_helper(self, key: tuple[str, str]) -> None:
        """Derselbe Helfer (gleiches from im Call) unter anderem Relay-Label bzw. Absender
        (Produktentscheidung 20.10.: nach Deploy neues Token "devbox" statt "laptop-01"): der neueste Eintrag
        gewinnt, ältere Helfer-Boards dieses Helfers fallen aus Cache und Rückkehr-Ablage."""
        from .helpers import helper_ident  # noqa: PLC0415

        me = helper_ident(key[1].split("#", 1)[1])

        def same(t: str) -> bool:
            return t.startswith("operator.status#") and helper_ident(t.split("#", 1)[1]) == me

        for k in [k for k in self._last if k != key and same(k[1])]:
            self._last.pop(k, None)
        for _at, topics in self._gone.values():
            for t in [t for t in topics if same(t)]:
                topics.pop(t, None)

    def forget(self, sender: str | None) -> None:
        """Operator hat den Raum verlassen: sein Stand wird nicht mehr ausgespielt (Karten
        bleiben, sie gehören dem Call), bleibt aber GONE_KEEP_S für seine Rückkehr liegen."""
        keys = [k for k in self._last if k[0] == sender]
        if not keys or not sender:
            return
        self._gone[sender] = (self._clock(), {k[1]: self._last.pop(k) for k in keys})
        self._prune_gone()
        self._changed()

    def back(self, sender: str | None) -> int:
        """Operator (wieder) im Raum: aufgehobenen Stand übernehmen, ohne neuere Pakete zu
        überschreiben. -> Anzahl übernommener Topics."""
        self._prune_gone()
        got = self._gone.pop(sender or "", None)
        if not got:
            return 0
        n = 0
        for topic, val in got[1].items():
            if (sender, topic) not in self._last:
                self._last[(sender, topic)] = val
                n += 1
        self._changed()
        return n

    def _prune_gone(self) -> None:
        now = self._clock()
        for k in [k for k, (at, _) in self._gone.items() if now - at > GONE_KEEP_S]:
            del self._gone[k]

    def card_packets(self) -> list[tuple[str, dict]]:
        """[(Absender, Karte)] der gemerkten Karten (Worker-Neustart: Bild-Kontext für Delta)."""
        return [(op, obj) for op, obj, _at in self._cards]

    def set_card_context(self, cid: str, context: str) -> bool:
        """Abgeschriebener Bild-Kontext (Rückfall) an der gemerkten Karte, damit er einen Neustart
        übersteht. Browser bekommen ihn nie (replay)."""
        for i, (op, obj, at) in enumerate(self._cards):
            if obj.get("id") == cid:
                self._cards[i] = (op, {**obj, "context": context}, at)
                self._changed()
                return True
        return False

    # ---- Persistenz (callstate.py) ---------------------------------------- #
    def to_dict(self) -> dict:
        """Stand für die Platte, Zeiten als Wanduhr (Monotonuhr gilt nur im Prozess)."""
        now, wall = self._clock(), self._wall()

        def w(at: float) -> float:
            return round(wall - (now - at), 3)

        return {
            "v": 1,
            "last": [[op, topic, obj, w(at), w(chg)] for (op, topic), (obj, at, chg) in self._last.items()],
            "cards": [[op, obj, w(at)] for op, obj, at in self._cards],
            "gone": [[op, w(gat), [[t, obj, w(at), w(chg)] for t, (obj, at, chg) in d.items()]]
                     for op, (gat, d) in self._gone.items()],
        }

    def load_dict(self, d: object, present: set[str] | None = None) -> int:
        """Stand von to_dict übernehmen (ersetzt alles). Operatoren, die nicht in `present`
        sind (None = alle gelten als da), landen bei den Gegangenen. -> Anzahl Pakete."""
        if not isinstance(d, dict):
            return 0
        now, wall = self._clock(), self._wall()

        def m(ts: object) -> float:
            return now - max(0.0, wall - float(ts)) if isinstance(ts, (int, float)) else now

        def val(obj: dict, at: object, chg: list) -> tuple[dict, float, float]:
            t = m(at)   # Stand von vor der Änderungszeit (nur at): Änderung = Ankunft
            return obj, t, min(t, m(chg[0])) if chg else t

        last: dict[tuple[str, str], tuple[dict, float, float]] = {}
        gone: dict[str, tuple[float, dict[str, tuple[dict, float, float]]]] = {}
        for row in d.get("last") or []:
            if (isinstance(row, list) and len(row) in (4, 5) and isinstance(row[0], str)
                    and isinstance(row[1], str) and isinstance(row[2], dict)):
                if present is None or row[0] in present:
                    last[(row[0], row[1])] = val(row[2], row[3], row[4:])
                else:
                    gone.setdefault(row[0], (now, {}))[1][row[1]] = val(row[2], row[3], row[4:])
        cards = [(r[0], r[1], m(r[2])) for r in d.get("cards") or []
                 if isinstance(r, list) and len(r) == 3 and isinstance(r[0], str) and isinstance(r[1], dict)]
        for row in d.get("gone") or []:
            if not (isinstance(row, list) and len(row) == 3 and isinstance(row[0], str)):
                continue
            entry = gone.setdefault(row[0], (m(row[1]), {}))
            for t in row[2] if isinstance(row[2], list) else []:
                if isinstance(t, list) and len(t) in (3, 4) and isinstance(t[0], str) and isinstance(t[1], dict):
                    entry[1].setdefault(t[0], val(t[1], t[2], t[3:]))
        self._last, self._cards, self._gone = last, cards[-CARDS_MAX:], gone
        self._prune_gone()
        return len(self._last) + len(self._cards) + sum(len(v[1]) for v in self._gone.values())

    def replay(self) -> list[tuple[str, bytes]]:
        """[(topic, payload)] für einen neuen Teilnehmer, ältestes Paket zuerst."""
        now = self._clock()
        out = []
        items = [(at, op, topic.split("#", 1)[0], obj, chg) for (op, topic), (obj, at, chg) in self._last.items()]
        items += [(at, op, CARD_TOPIC, obj, at) for op, obj, at in self._cards]
        for at, op, topic, obj, chg in sorted(items, key=lambda x: x[0]):
            out_obj = {**obj, "op": op, "age_s": round(max(0.0, now - at), 1), "replay": True}
            if topic == CARD_TOPIC:
                out_obj.pop("context", None)   # Bild-Kontext (cardctx.py) nur für Delta, nie zum Browser
            if topic in TOPICS and chg < at:   # Wiederholung: Alter der letzten Änderung (Board bzw. Feed)
                out_obj["chg_age_s"] = round(max(0.0, now - chg), 1)
            payload = json.dumps(out_obj, ensure_ascii=False).encode("utf-8")
            if len(payload) <= MAX_BYTES:
                out.append((topic, payload))
        return out

    async def replay_to(self, room: Any, identity: str) -> int:
        """Letzten Stand nur an `identity` schicken; Anzahl gesendeter Pakete."""
        n = 0
        for topic, payload in self.replay():
            try:
                await room.local_participant.publish_data(payload=payload, topic=topic, reliable=True,
                                                          destination_identities=[identity])
                n += 1
            except Exception as e:  # noqa: BLE001
                logger.warning("[boardcache] replay %s an %s: %s", topic, identity, e)
        return n
