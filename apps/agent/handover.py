"""Make-before-break beim harten Stopp einer Farbe (Vorfall 19.10.2026 cobalt-bold-drift-5Z7D).

Zweiter Deploy während eines Calls: die Farbe, die starten soll, zieht noch Calls einer älteren
Release ab. voicehook-release gibt ihr VH_DRAIN_GRACE s, dann SIGKILL. Vorher lief danach
nur der Redispatch-Wächter, und der dispatchte nie: LiveKit führt den Job eines per SIGKILL
beendeten Workers für immer als JS_RUNNING (kein Job-Ende gemeldet), _dispatch_plan hielt
das für einen lebenden Delta. Dazu saß der tote Teilnehmer noch ~20 s im Raum
(PEER_CONNECTION_DISCONNECTED), der Mensch sprach ins Leere, die Seite gab nach 30 s auf.

Jetzt, aufgerufen von infra/systemd/voicehook-release (clear_color) aus der NEUEN Release:

  python -m agent.handover before <farbe> --state F [--wait S]
      Laufende Jobs der Farbe finden (worker_id der Jobs gegen die "registered worker"-Zeilen
      im Log der Farbe, pid = MainPID der Unit), je Raum einen neuen Delta dispatchen
      (Metadaten der alten Dispatch + vh_takeover=<alte Identität>; LiveKit gibt den Job einem
      nicht-draining Worker, also der aktiven Farbe), bis S s warten, bis er im Raum sitzt.
      Der neue Delta bleibt trotz des alten im Raum (worker.other_voice_agent mit takeover).
  python -m agent.handover after <farbe> --state F [--wait S]
      Nach dem SIGKILL: die toten Teilnehmer sofort entfernen (RemoveParticipant statt ~20 s
      Timeout), Räume mit Mensch und ohne Delta direkt neu besetzen (veraltete Dispatches
      löschen, CreateDispatch), bis S s warten.

Slot-Pool (Karte 135): <farbe> ist ein Slot (blue, green, amber, violet); die neuen Deltas gehen
auf den aktiven Slot aus /opt/voicehook/.color. Hart gestoppt wird nur noch, wenn kein Slot frei ist.

Fehler blockieren nie den Deploy (Exit 0, Meldungen auf stdout/stderr). Kein Inhalt im Log.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass

TAKEOVER_KEY = "vh_takeover"
UNITS = ("voicehook-agent", "voicehook-agent-live")


def takeover_from_metadata(metadata: object) -> str:
    """Identität des Deltas, den dieser Job ablöst ('' = kein Takeover)."""
    if not isinstance(metadata, str) or not metadata.strip():
        return ""
    try:
        data = json.loads(metadata)
    except ValueError:
        return ""
    v = data.get(TAKEOVER_KEY) if isinstance(data, dict) else None
    return v if isinstance(v, str) else ""


def with_takeover(metadata: str, identity: str) -> str:
    """Metadaten der alten Dispatch (z. B. Live-Stimme) + vh_takeover."""
    data: dict = {}
    if metadata and metadata.strip():
        with contextlib.suppress(ValueError):
            loaded = json.loads(metadata)
            if isinstance(loaded, dict):
                data = loaded
    data[TAKEOVER_KEY] = identity
    return json.dumps(data, separators=(",", ":"))


def _is_agent(p: dict) -> bool:
    return p.get("kind") in (4, "AGENT")


# ----- welche Worker gehören zu welcher Farbe ----------------------------------------
def _main_pid(unit: str, systemctl: str) -> int:
    try:
        out = subprocess.run([systemctl, "show", "-p", "MainPID", "--value", unit],
                             capture_output=True, text=True, timeout=10).stdout.strip()
        return int(out or 0)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 0


def worker_ids_from_logs(lines: list[str], pids: set[int]) -> set[str]:
    """LiveKit-Worker-IDs ("registered worker", JSON-Logzeile) der Prozesse `pids`."""
    ids: set[str] = set()
    for line in lines:
        if '"registered worker"' not in line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if rec.get("message") == "registered worker" and rec.get("pid") in pids and rec.get("id"):
            ids.add(str(rec["id"]))
    return ids


def color_worker_ids(color: str, *, logdir: str = "/var/log", systemctl: str = "systemctl") -> set[str]:
    pids = {_main_pid(f"{u}@{color}", systemctl) for u in UNITS} - {0}
    if not pids:
        return set()
    lines: list[str] = []
    for u in UNITS:
        for suffix in (".log.1", ".log"):  # Rotation um Mitternacht: Registrierung kann in .1 stehen
            path = os.path.join(logdir, f"{u}-{color}{suffix}")
            with contextlib.suppress(OSError), open(path, encoding="utf-8", errors="replace") as f:
                lines.extend(f)
    return worker_ids_from_logs(lines, pids)


# ----- LiveKit (Box-lokal, twirp) -----------------------------------------------------
class LiveKit:
    """Dünne twirp-Hülle; in Tests ersetzt."""

    def __init__(self) -> None:
        from . import redispatch
        self._rd = redispatch

    def rooms(self) -> list[str]:
        return self._rd._lk_rooms()

    def participants(self, room: str) -> list[dict]:
        return self._rd._lk_participants(room)

    def dispatches(self, room: str) -> list[dict]:
        return self._rd._twirp("ListDispatch", {"room": room}, {"roomAdmin": True, "room": room},
                               service="AgentDispatchService").get("agent_dispatches") or []

    def create_dispatch(self, room: str, agent: str, metadata: str) -> str:
        body = {"room": room, "agent_name": agent, **({"metadata": metadata} if metadata else {})}
        return str(self._rd._twirp("CreateDispatch", body, {"roomAdmin": True, "room": room},
                                   service="AgentDispatchService").get("id") or "")

    def delete_dispatch(self, room: str, dispatch_id: str) -> None:
        self._rd._twirp("DeleteDispatch", {"dispatch_id": dispatch_id, "room": room},
                        {"roomAdmin": True, "room": room}, service="AgentDispatchService")

    def remove_participant(self, room: str, identity: str) -> None:
        self._rd._twirp("RemoveParticipant", {"room": room, "identity": identity},
                        {"roomAdmin": True, "room": room})


@dataclass
class Target:
    room: str
    identity: str      # Teilnehmer des alten Deltas
    agent: str         # voice-ai | voice-ai-live
    metadata: str      # Metadaten der alten Dispatch (Live-Stimme)
    dispatch_id: str


def find_targets(lk: LiveKit, old_ids: set[str], active_ids: set[str]) -> list[Target]:
    """Laufende Jobs der alten Farbe, deren Delta im Raum sitzt. Ohne bekannte alte IDs:
    alles, was nicht auf der aktiven Farbe läuft (nur wenn deren IDs bekannt sind)."""
    if not old_ids and not active_ids:
        return []

    def old(worker: str) -> bool:
        return worker in old_ids if old_ids else bool(worker) and worker not in active_ids

    out: list[Target] = []
    for room in lk.rooms():
        try:
            present = {p.get("identity") for p in lk.participants(room) if _is_agent(p)}
            dispatches = lk.dispatches(room)
        except Exception as e:  # noqa: BLE001
            print(f"   handover: {room}: {type(e).__name__}", file=sys.stderr)
            continue
        for d in dispatches:
            for j in (d.get("state") or {}).get("jobs") or []:
                st = j.get("state") or {}
                ident = st.get("participant_identity") or ""
                if st.get("status") == "JS_RUNNING" and old(st.get("worker_id") or "") and ident in present:
                    out.append(Target(room, ident, d.get("agent_name") or os.environ.get("VOICEHOOK_DISPATCH_AGENT", "voice-ai"),
                                      d.get("metadata") or "", d.get("id") or ""))
    return out


def _new_delta(parts: list[dict], old: str) -> bool:
    return any(_is_agent(p) and p.get("identity") != old for p in parts)


_LIVE_JOB = {"JS_PENDING", "JS_RUNNING", None, ""}


def _place(lk: LiveKit, t: Target, metadata: str, wait_s: float, clock: Callable[[], float],
           sleep: Callable[[float], None], retry_s: float = 4.0, step: float = 0.25) -> bool:
    """Dispatch und bis wait_s s warten, bis ein neuer Delta im Raum sitzt. Bekommt die Dispatch
    binnen retry_s keinen lebenden Job (e2e 19.10.: ein Worker mit nur einem vorgewärmten
    Prozess lehnt den zweiten Job im selben Moment ab, "no workers with sufficient capacity"),
    wird sie gelöscht und neu angelegt."""
    end = clock() + wait_s
    did = ""
    while True:
        if not did:
            try:
                did = lk.create_dispatch(t.room, t.agent, metadata) or "?"
            except Exception as e:  # noqa: BLE001
                print(f"   handover: room={t.room} dispatch failed: {type(e).__name__}", file=sys.stderr)
                did = "?"
            t_try = clock()
        with contextlib.suppress(Exception):
            if _new_delta(lk.participants(t.room), t.identity):
                return True
        if clock() >= end:
            return False
        if did != "?" and clock() - t_try >= retry_s:
            with contextlib.suppress(Exception):
                d = next((x for x in lk.dispatches(t.room) if x.get("id") == did), None)
                jobs = ((d or {}).get("state") or {}).get("jobs") or []
                if not any((j.get("state") or {}).get("status") in _LIVE_JOB for j in jobs):
                    lk.delete_dispatch(t.room, did)  # ohne (lebenden) Job: neu versuchen
                    print(f"   handover: room={t.room} dispatch got no worker, retry")
                    did = ""
                    continue
            t_try = clock()  # Job läuft, Delta tritt gerade bei: weiter warten
        sleep(step)


def before(lk: LiveKit, targets: list[Target], wait_s: float, *,
           clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> dict[str, bool]:
    """Make: je Raum nacheinander einen neuen Delta (Takeover) dispatchen und auf ihn warten."""
    ok: dict[str, bool] = {}
    for t in targets:
        print(f"   handover: room={t.room} {t.identity} -> new {t.agent} (takeover)")
        ok[t.room] = _place(lk, t, with_takeover(t.metadata, t.identity), wait_s, clock, sleep)
        print(f"   handover: room={t.room} new Delta {'in the room' if ok[t.room] else 'NOT in the room yet'}")
    return ok


def _human(p: dict) -> bool:
    from .redispatch import is_human
    return is_human(p)


def after(lk: LiveKit, targets: list[Target], wait_s: float, *,
          clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> dict[str, bool]:
    """Break ist passiert (SIGKILL): Geister weg, fehlende Deltas sofort neu besetzen."""
    for t in targets:
        with contextlib.suppress(Exception):  # schon weg: egal
            lk.remove_participant(t.room, t.identity)
            print(f"   handover: room={t.room} removed dead {t.identity}")
    ok: dict[str, bool] = {}
    for t in {t.room: t for t in targets}.values():
        try:
            parts = lk.participants(t.room)
        except Exception:  # noqa: BLE001
            continue
        if _new_delta(parts, t.identity) or not any(_human(p) for p in parts):
            continue
        with contextlib.suppress(Exception):  # alte/tote Dispatches weg (JS_RUNNING für immer)
            for d in lk.dispatches(t.room):
                if d.get("agent_name") == t.agent and d.get("id"):
                    lk.delete_dispatch(t.room, d["id"])
        print(f"   handover: room={t.room} no Delta after the stop -> {t.agent}")
        ok[t.room] = _place(lk, t, t.metadata, wait_s, clock, sleep)
        print(f"   handover: room={t.room} Delta {'back' if ok[t.room] else 'NOT back yet (redispatch watcher retries)'}")
    return ok


def _load_env(root: str) -> None:
    """LIVEKIT_* aus <root>/.env, falls nicht gesetzt (voicehook-release läuft ohne EnvironmentFile)."""
    with contextlib.suppress(OSError), open(os.path.join(root, ".env"), encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _slot(v: str) -> str:
    """Slot-Name (voicehook-release VH_SLOTS: blue, green, amber, violet ...)."""
    if not re.fullmatch(r"[a-z]{1,16}", v or ""):
        raise argparse.ArgumentTypeError(f"bad slot {v!r}")
    return v


def active_slot(root: str, slot: str) -> str:
    """Aktiver Slot aus <root>/.color, auf den die neuen Deltas gehen ('' = unbekannt oder
    derselbe Slot). Bei zwei Farben war das immer die andere; im Slot-Pool (bis zu 4 Slots,
    Karte 135) ist es der in .color."""
    try:
        with open(os.path.join(root, ".color"), encoding="utf-8") as f:
            act = f.read().strip()
    except OSError:
        return ""
    return act if re.fullmatch(r"[a-z]{1,16}", act) and act != slot else ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m agent.handover")
    ap.add_argument("phase", choices=("before", "after"))
    ap.add_argument("color", type=_slot)
    ap.add_argument("--state", required=True)
    ap.add_argument("--wait", type=float, default=15.0)
    a = ap.parse_args(argv)
    _load_env(os.environ.get("VOICEHOOK_ROOT", "/opt/voicehook"))
    try:
        lk = LiveKit()
        if a.phase == "before":
            root = os.environ.get("VOICEHOOK_ROOT", "/opt/voicehook")
            other = active_slot(root, a.color)
            sc = os.environ.get("VOICEHOOK_SYSTEMCTL", "systemctl")
            active = color_worker_ids(other, systemctl=sc) if other else set()
            targets = find_targets(lk, color_worker_ids(a.color, systemctl=sc), active)
            with open(a.state, "w", encoding="utf-8") as f:
                json.dump([asdict(t) for t in targets], f)
            print(f"   handover: {len(targets)} call(s) on {a.color}")
            before(lk, targets, a.wait)
        else:
            try:
                with open(a.state, encoding="utf-8") as f:
                    targets = [Target(**t) for t in json.load(f)]
            except (OSError, ValueError, TypeError):
                targets = []
            after(lk, targets, a.wait)
    except Exception as e:  # noqa: BLE001  nie den Deploy blockieren
        print(f"   handover {a.phase}: {type(e).__name__}: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
