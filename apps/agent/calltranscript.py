"""Verlauf des Calls für eigene Agenten (Produktentscheidung 06.11.2026: "Wieso kann Timo nicht den ganzen Call
lesen?", "Delta kann auf Bitte den Verlauf an einen Agenten per Datenkanal schicken").

Ein Agent, der später beitritt, sah bisher nur die Zeilen ab seinem Beitritt (`transcript` geht live
raus, der Worker hielt nichts vor). Hier der Puffer je Worker-Job: jede FINALE Mitschrift-Zeile
(Mensch, Delta, Agentensatz) mit {id, t, speaker, role, text}, an derselben Stelle gefüttert, an der
der Worker sie auf `transcript` veröffentlicht. Zwischenfassungen nie; eine gehaltene Zeile
(hold_turn, dieselbe id wächst) ersetzt ihre frühere Fassung am Platz statt sich zu vervielfachen.

Protokoll (Datenkanal, JSON):
  Abruf   Agent -> Worker  `operator.transcript_request` {id, since_s?, max_lines?}
          since_s = nur die letzten since_s Sekunden, max_lines = höchstens so viele (die jüngsten).
  Antwort Worker -> NUR die Identität des Absenders (destination_identities) auf
          `operator.transcript` {id, part, parts, lines:[{id, t, speaker, role, text, interrupted?, cut?}],
          truncated, total}; große Antworten in Teilen (part 1..parts, je höchstens PART_BYTES),
          dieselbe id in allen Teilen. Kein eigener Agent: {id, error:"not_allowed"} (ein Teil).
  Delta   (Werkzeug send_transcript) -> genau ein eigener Agent, gleiches Topic, ohne Abruf-id,
          mit by:"delta" (und minutes, wenn die Person einen Zeitraum nannte).

Datenschutz (Karte 39, 10d): nur eigene Agenten des Raums (vom Server signiertes vh.owner_agent=1,
kanban_delta.is_owner_agent), nie Gäste, nie Menschen über diesen Weg. Nur im Speicher dieses Jobs,
nie auf Platte, weg mit dem Call-Ende (clear() im Shutdown). Logs nur Metadaten (Zeilen, Zeichen,
Teile), nie Text, Sprecher oder Identitäten.
"""

from __future__ import annotations

import json
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger("voicehook.calltranscript")

TOPIC_REQUEST = "operator.transcript_request"
TOPIC = "operator.transcript"

MAX_LINES = 2000          # je Call; älteste fallen zuerst weg
MAX_CHARS = 400_000       # je Call (Textzeichen)
PART_BYTES = 12_000       # je Datenpaket (ganzes JSON), unter boardcache.MAX_BYTES / bridge-Grenze
ID_MAX = 64
SINCE_MAX_S = 24 * 3600
ROLES = ("user", "agent", "operator")
_DEFAULT_SPEAKER = {"user": "Nutzer", "agent": "Delta", "operator": "Agent"}


class CallTranscript:
    """Ringpuffer der finalen Zeilen eines Calls, nur im Speicher."""

    def __init__(self, *, max_lines: int = MAX_LINES, max_chars: int = MAX_CHARS,
                 clock: Callable[[], float] = time.time) -> None:
        self._lines: OrderedDict[str, dict] = OrderedDict()
        self._chars = 0
        self._max_lines = max_lines
        self._max_chars = max_chars
        self._clock = clock
        self._n = 0
        self.dropped = 0      # wegen der Deckel verworfene Zeilen (truncated)

    def __len__(self) -> int:
        return len(self._lines)

    @property
    def chars(self) -> int:
        return self._chars

    def note(self, msg: dict) -> None:
        """Eine veröffentlichte Mitschrift-Zeile; nur finale zählen. Gleiche id = neue Fassung
        derselben Zeile (hold_turn, Delta-Final nach Zwischenfassung): ersetzt am Platz."""
        if not isinstance(msg, dict) or not msg.get("final"):
            return
        role = str(msg.get("role") or "")
        text = " ".join(str(msg.get("text") or "").split())
        if role not in ROLES or not text:
            return
        lid = str(msg.get("id") or "")
        if not lid:
            self._n += 1
            lid = f"x-{self._n}"
        t = msg.get("t")
        try:
            t = round(float(t), 3) if t is not None else round(self._clock(), 3)
        except (TypeError, ValueError):
            t = round(self._clock(), 3)
        line = {"id": lid, "t": t, "speaker": str(msg.get("speaker") or _DEFAULT_SPEAKER[role]),
                "role": role, "text": text}
        if msg.get("interrupted") is True:
            line["interrupted"] = True
        old = self._lines.get(lid)
        if old is not None:
            self._chars -= len(old["text"])
            line["t"] = old["t"]          # Sprechbeginn bleibt der der ersten Fassung
            self._lines[lid] = line       # Platz bleibt (OrderedDict behält die Reihenfolge)
        else:
            self._lines[lid] = line
        self._chars += len(text)
        while self._lines and (len(self._lines) > self._max_lines or self._chars > self._max_chars):
            _k, gone = self._lines.popitem(last=False)
            self._chars -= len(gone["text"])
            self.dropped += 1

    def lines(self, *, since_s: float | None = None, max_lines: int | None = None) -> tuple[list[dict], bool]:
        """-> (Zeilen nach Sprechbeginn sortiert, truncated). truncated: es fehlt etwas, das im
        Fenster läge (Deckel des Puffers bzw. max_lines)."""
        out = sorted((dict(x) for x in self._lines.values()), key=lambda x: x["t"])
        truncated = False
        if since_s is not None:
            cut = self._clock() - since_s
            if self.dropped and (not out or out[0]["t"] >= cut):
                truncated = True       # Älteres fehlt evtl., es könnte ins Fenster fallen
            out = [x for x in out if x["t"] >= cut]
        elif self.dropped:
            truncated = True
        if max_lines is not None and len(out) > max_lines:
            out = out[len(out) - max_lines:] if max_lines > 0 else []
            truncated = True
        return out, truncated

    def clear(self) -> None:
        self._lines.clear()
        self._chars = 0
        self.dropped = 0


def _enc(obj: dict) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()


def _fit(line: dict, limit: int) -> dict:
    """Eine einzelne Zeile, die allein nicht in ein Paket passt: Text kürzen, cut:true."""
    if len(_enc(line)) <= limit:
        return line
    out = dict(line, cut=True)
    text = out["text"]
    while text and len(_enc(dict(out, text=text))) > limit:
        text = text[: max(0, int(len(text) * 0.9) - 1)]
    out["text"] = text
    return out


def packets(head: dict, lines: list[dict], truncated: bool, *, part_bytes: int = PART_BYTES) -> list[bytes]:
    """Antwort in Teile je höchstens part_bytes (ganzes JSON). head = {id} bzw. {by, minutes?}."""
    total = len(lines)
    env = {**head, "part": 99999, "parts": 99999, "truncated": bool(truncated), "total": total, "lines": []}
    room = part_bytes - len(_enc(env))
    groups: list[list[dict]] = [[]]
    used = 0
    for ln in lines:
        ln = _fit(ln, room - 2)
        size = len(_enc(ln)) + 1
        if groups[-1] and used + size > room:
            groups.append([])
            used = 0
        groups[-1].append(ln)
        used += size
    n = len(groups)
    return [_enc({**head, "part": i + 1, "parts": n, "truncated": bool(truncated), "total": total,
                  "lines": g}) for i, g in enumerate(groups)]


def _num(v: object, lo: float, hi: float) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v if lo <= v <= hi else None


Publish = Callable[..., Awaitable[Any]]


async def _send(publish: Publish, ident: str, parts: list[bytes]) -> bool:
    try:
        for p in parts:
            await publish(payload=p, topic=TOPIC, reliable=True, destination_identities=[ident])
    except Exception as e:  # noqa: BLE001
        logger.warning("[call-transcript] senden fehlgeschlagen: %s", type(e).__name__)
        return False
    return True


async def on_request(buf: CallTranscript, publish: Publish, participant: Any, data: bytes,
                     is_owner: Callable[[Any], bool]) -> str:
    """operator.transcript_request eines Teilnehmers. Antwort nur an dessen Identität.
    -> "ok" | "not_allowed" | "ignored" (für Tests/Log)."""
    ident = str(getattr(participant, "identity", "") or "")
    if not ident:
        return "ignored"
    try:
        obj = json.loads(bytes(data).decode("utf-8"))
    except Exception:  # noqa: BLE001
        obj = None
    if not isinstance(obj, dict):
        obj = {}
    rid = str(obj.get("id") or "")[:ID_MAX]
    owner = False
    try:
        owner = bool(is_owner(participant))
    except Exception:  # noqa: BLE001  fail-closed
        owner = False
    if not owner:
        logger.info("[call-transcript] abruf abgelehnt (kein eigener Agent)")
        await _send(publish, ident, [_enc({"id": rid, "error": "not_allowed"})])
        return "not_allowed"
    since = _num(obj.get("since_s"), 0, SINCE_MAX_S)
    ml = _num(obj.get("max_lines"), 1, MAX_LINES)
    lines, truncated = buf.lines(since_s=since, max_lines=int(ml) if ml is not None else None)
    parts = packets({"id": rid}, lines, truncated)
    ok = await _send(publish, ident, parts)
    logger.info("[call-transcript] abruf ok=%s zeilen=%d zeichen=%d teile=%d truncated=%s fenster=%s",
                ok, len(lines), sum(len(x["text"]) for x in lines), len(parts), truncated,
                "ja" if since is not None else "nein")
    return "ok"


async def send_to(buf: CallTranscript, publish: Publish, ident: str, *,
                  minutes: float | None = None) -> tuple[bool, int]:
    """Delta schickt den Verlauf (bzw. die letzten `minutes`) an einen eigenen Agenten.
    Der Aufrufer hat die Eigentümerschaft geprüft. -> (gesendet, Zeilen)."""
    since = minutes * 60 if minutes else None
    lines, truncated = buf.lines(since_s=since)
    head = {"by": "delta", **({"minutes": minutes} if minutes else {})}
    parts = packets(head, lines, truncated)
    ok = await _send(publish, ident, parts)
    logger.info("[call-transcript] delta ok=%s zeilen=%d zeichen=%d teile=%d truncated=%s fenster=%s",
                ok, len(lines), sum(len(x["text"]) for x in lines), len(parts), truncated,
                "ja" if since is not None else "nein")
    return ok, len(lines)
