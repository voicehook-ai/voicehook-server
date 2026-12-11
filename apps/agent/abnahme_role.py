"""Rolle "abnahme": die zweite Instanz des neuen Release, die vor dem Umschalten geprüft wird (Karte XXXXXXXX).

Sie läuft auf einer KOPIE des State-Verzeichnisses (Sicherheitsblick Team 07.12.). Die Kopie enthält echte
Konten, Adressen und Telefonnummern, und die Instanz lädt dieselbe .env wie der echte Betrieb. Deshalb darf
aus dieser Rolle nichts nach außen gehen, das einen echten Menschen erreicht oder Geld kostet:

  gesperrt hier (fail-closed, an der Sende-Stelle):  E-Mail (Resend), Stripe-Checkout, RunPod (Power-GPU:
      Start, Stopp, Aufräumen), PostHog
  schon gesperrt über die Startjobs (server._prod_only):  SMS und Anrufe (Telnyx, SIP), Termin-Anrufe,
      alle Hintergrund-Schleifen
  gewollt offen:  LiveKit, STT, Modell, TTS (sonst gibt es keinen Abnahme-Call), aber nur für Räume mit
      dem Präfix ROOM_PREFIX und nur mit dem Abnahme-Worker

Erkennung: die HTTP-Instanz trägt VOICEHOOK_HTTP_ROLE=abnahme, der Worker liest die Rolle nie und hat nur
seinen Namen VOICEHOOK_AGENT_NAME=voice-ai-abnahme. Beides zählt. Gelesen wird zur Laufzeit, nie beim Import.

Zweite Sicherung außerhalb dieses Moduls: die Abnahme-Units setzen die Schlüssel der gesperrten Dienste auf
leer (voicehook-release), falls später eine neue Sende-Stelle ohne Aufruf von block() dazukommt.
"""

from __future__ import annotations

import contextlib
import logging
import os

logger = logging.getLogger("voicehook.abnahme")

ROLE_ENV = "VOICEHOOK_HTTP_ROLE"
AGENT_NAME_ENV = "VOICEHOOK_AGENT_NAME"
ROLE = "abnahme"
ABNAHME_AGENT_NAME = "voice-ai-abnahme"
# Räume der Abnahme tragen dieses Präfix. Der echte Worker nimmt sie nie an, der Abnahme-Worker nimmt nur sie.
ABNAHME_ROOM_PREFIX = "abn-"


class AbnahmeBlocked(RuntimeError):
    """Eine Wirkung nach außen wurde in Rolle abnahme verweigert. str(e) nennt nur die Art, nie Inhalt."""


def is_abnahme() -> bool:
    return (os.environ.get(ROLE_ENV, "").strip().lower() == ROLE
            or os.environ.get(AGENT_NAME_ENV, "").strip() == ABNAHME_AGENT_NAME)


def blocked(what: str) -> bool:
    """True, wenn diese Wirkung hier nicht erlaubt ist. Loggt jede Verweigerung mit der Art (nie Inhalt,
    nie Empfänger). Für Stellen, die still nichts tun sollen (PostHog)."""
    if not is_abnahme():
        return False
    logger.warning("[abnahme] gesperrt: %s", what)
    return True


def block(what: str) -> None:
    """Wirft AbnahmeBlocked, wenn diese Wirkung hier nicht erlaubt ist. Für Stellen, an denen der Aufrufer
    einen Fehler sehen soll (Mail, Stripe, RunPod)."""
    if blocked(what):
        raise AbnahmeBlocked(f"blocked in role abnahme: {what}")


def is_abnahme_room(room: str | None) -> bool:
    return str(room or "").startswith(ABNAHME_ROOM_PREFIX)


def worker_may_take(room: str | None) -> bool:
    """Darf DIESER Worker-Prozess den Raum annehmen? Der Abnahme-Worker nur Räume mit Präfix, jeder andere
    Worker nie einen Raum mit Präfix. So kann ein Abnahme-Raum nie beim echten Worker landen (der in den
    echten Zustand schriebe) und ein echter Raum nie beim Abnahme-Worker."""
    return is_abnahme_room(room) == is_abnahme()


async def request_job(req: object) -> None:
    """request_fnc für jeden Worker (normal, Live, Delta 2, Abnahme): annehmen, außer worker_may_take sagt nein.
    Abgelehnt wird mit einer Logzeile ohne Raumnamen.

    Im Zweifel für den Kunden (Review #1075): scheitert schon das Lesen des Raums oder die Prüfung, nimmt
    ein echter Worker den Job an wie die Bibliothek ohne diese Funktion. Ein Fehler hier darf nie einen echten
    Call verlieren. Der Abnahme-Worker lehnt im selben Fall ab: er darf nur nachweislich eigene Räume nehmen."""
    try:
        room = str(getattr(getattr(req, "room", None), "name", "") or "")
        take = worker_may_take(room)
        abn_room = is_abnahme_room(room)
    except Exception as e:  # noqa: BLE001
        take, abn_room = True, False
        try:
            take = not is_abnahme()
        except Exception:  # noqa: BLE001
            take = True
        with contextlib.suppress(Exception):
            logger.error("[abnahme] job-prüfung fehlgeschlagen (%s), %s", type(e).__name__,
                         "angenommen" if take else "abgelehnt")
    if not take:
        with contextlib.suppress(Exception):   # auch eine Logzeile darf die Antwort an LiveKit nie verhindern
            logger.warning("[abnahme] job abgelehnt worker=%s abnahme_raum=%s",
                           os.environ.get(AGENT_NAME_ENV, "") or "-", abn_room)
        # reject() der Bibliothek hat terminate=True als Standard: der Job geht an keinen anderen Worker. Das ist
        # hier gewollt, ein Abnahme-Raum soll nicht beim nächsten echten Worker landen.
        await req.reject()
        return
    await req.accept()


def room_guard(room: str | None, what: str) -> None:
    """Fail-closed am LiveKit-Zugang (Sicherheitsblick Team 07.12., L2): in Rolle abnahme gibt es Zugang nur
    zu Räumen mit dem Präfix. Aufgerufen dort, wo ein Zugang ausgestellt wird (Teilnehmer-Token, Admin-JWT für
    Anlegen, Löschen, Daten senden, Teilnehmer-Aktionen, Dispatch); ohne Zugang kein Aufruf. Die Kopie des
    Zustands enthält echte Raumnamen, die Instanz hat denselben LiveKit-Schlüssel wie der echte Betrieb.
    Außerhalb der Rolle tut die Funktion nichts: der echte Betrieb bleibt, wie er ist."""
    if is_abnahme() and not is_abnahme_room(room):
        with contextlib.suppress(Exception):
            logger.warning("[abnahme] gesperrt: %s auf einem Raum ohne Präfix", what)
        raise AbnahmeBlocked(f"blocked in role abnahme: {what} on a room without the abnahme prefix")


# Räume der Annahme-Probe nach dem Umschalten (infra/systemd/annahme_probe.py, probe_room.PROBE_PREFIX): der Worker
# verlässt so einen Raum nach wenigen Sekunden, ohne Session. Ein Teilnehmer-Token gibt es dafür nie.
PROBE_ROOM_PREFIX = "probe-"


def reserved_for_abnahme(room: str | None) -> bool:
    """L1: außerhalb der Rolle darf kein Raum mit dem Präfix entstehen (auch kein frei gewählter Name), sonst
    lehnte der echte Worker einen Kunden-Call ab (worker_may_take). Probe-Räume sind in jeder Rolle für
    Menschen und Agenten gesperrt: sie gehören nur der Annahme-Probe des Deploys."""
    r = str(room or "")
    return r.startswith(PROBE_ROOM_PREFIX) or (is_abnahme_room(r) and not is_abnahme())


def own_rooms(names: list[str]) -> list[str]:
    """Raumliste für Wächter, die über ALLE Räume laufen (redispatch, handover): jede Seite sieht nur ihre
    eigenen. Der echte Wächter fasst so nie einen Abnahme-Raum an (kein Nach-Dispatch des echten Workers,
    kein Löschen mitten im Prüf-Gespräch), die Abnahme nie einen echten."""
    mine = is_abnahme()
    # Probe-Räume des Deploys gehören niemandem außer der Probe (Review #1077): bleibt einer wegen eines
    # Fehlers stehen, soll ihn kein Wächter als beendeten Call vormerken.
    return [n for n in names if is_abnahme_room(n) == mine and not str(n or "").startswith(PROBE_ROOM_PREFIX)]


__all__ = ["room_guard", "reserved_for_abnahme", "own_rooms", "PROBE_ROOM_PREFIX", "ROLE", "ABNAHME_AGENT_NAME", "ABNAHME_ROOM_PREFIX", "AbnahmeBlocked", "is_abnahme", "blocked", "block",
           "is_abnahme_room", "worker_may_take", "request_job"]
