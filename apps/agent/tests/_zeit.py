"""Zeit-Helfer für Tests, die sonst an der echten Uhr hängen (CI rot am 07.12. um Mitternacht Berliner Zeit).

"Ganzer Tag Ruhezeit" lässt sich mit quiet_from/quiet_to nicht ausdrücken: der Bereich ist halboffen, mit
"00:00" bis "23:59" ist die Minute 23:59 keine Ruhezeit (call_me.in_quiet_hours). Ein Test, der eine Ablehnung
wegen Ruhezeit erwartet, nimmt deshalb ein Fenster UM JETZT, das zu jeder Uhrzeit gilt."""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


def ruhe_jetzt(tz: str = "Europe/Berlin", *, now: datetime | None = None) -> dict[str, str]:
    """{"quiet_from", "quiet_to"}: zwei Stunden vor bis zwei Stunden nach jetzt, in der Zeitzone des Kontos.
    Geht das Fenster über Mitternacht, ist quiet_from größer als quiet_to; in_quiet_hours kann das."""
    local = (now or datetime.now(ZoneInfo(tz))).astimezone(ZoneInfo(tz))
    return {"quiet_from": (local - timedelta(hours=2)).strftime("%H:%M"),
            "quiet_to": (local + timedelta(hours=2)).strftime("%H:%M")}
