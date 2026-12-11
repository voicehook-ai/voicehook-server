"""Entrypoint: FastAPI surface and/or LiveKit worker.

- `python -m agent http`: nur HTTP (:7400), eigener Dienst `voicehook-http` auf der Box.
  uvicorn läuft im Hauptthread und beendet sich bei SIGTERM sauber (offene Requests
  bekommen 5 s).
- `python -m agent start|dev`: LiveKit-Worker. Ohne VOICEHOOK_HTTP_DISABLED=1 startet
  zusätzlich uvicorn in einem Hintergrund-Thread (lokale Entwicklung, ein Prozess).
  Auf der Box laufen die Worker als voicehook-agent@blue/green mit HTTP_DISABLED=1,
  damit zwei Farben gleichzeitig laufen können (Blue/Green-Deploy, docs/DEPLOY.md).
"""

from __future__ import annotations

import logging
import os
import sys
import threading

import uvicorn


def _serve_http() -> None:
    from .server import app

    port = int(os.environ.get("VOICEHOOK_HTTP_PORT", "7400"))
    host = os.environ.get("VOICEHOOK_HTTP_HOST", "127.0.0.1")
    config = uvicorn.Config(app, host=host, port=port, log_config=None, timeout_graceful_shutdown=5)
    _DrainingServer(config).run()


# Zwischen Drain und uvicorn-Shutdown: wartende Long-Polls antworten noch (join 503
# "server restarting", next timeout+reconnect). Sonst schließt sse_starlette beim Shutdown
# sofort jeden SSE-Strom und /mcp-Aufrufe enden ohne JSON (P0 10.10., 13:33 UTC).
DRAIN_GRACE_S = 2.0


class _DrainingServer(uvicorn.Server):
    """SIGTERM (Deploy): erst Bridge-Sessions in den Neustart-Modus (bleiben gespeichert,
    wartende `next`/`join` antworten sofort), nach DRAIN_GRACE_S der normale uvicorn-Shutdown.
    Ein zweites Signal beendet sofort."""

    def handle_exit(self, sig, frame) -> None:  # noqa: ANN001
        from . import bridge  # noqa: PLC0415

        first = not bridge.DRAINING
        bridge.begin_drain()
        if first and DRAIN_GRACE_S > 0:
            t = threading.Timer(DRAIN_GRACE_S, super().handle_exit, args=(sig, frame))
            t.daemon = True
            t.start()
            return
        super().handle_exit(sig, frame)


def _start_redispatch() -> None:
    # Abnahme-HTTP (VOICEHOOK_HTTP_ROLE=abnahme): nie der Wächter für alle Räume, sonst besetzt
    # er echte Calls mit voice-ai-abnahme (Team 09.11.)
    if os.environ.get("VOICEHOOK_HTTP_ROLE", "").strip().lower() == "abnahme":
        return
    from .redispatch import start_background

    start_background()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    if sys.argv[1:2] == ["http"]:
        # Box: Wächter läuft im HTTP-Dienst (überlebt Worker-Wechsel blue/green)
        _start_redispatch()
        _serve_http()
        return
    if os.environ.get("VOICEHOOK_DELTA2", "").strip() == "1":   # Delta 2 (eigene Unit voicehook-agent-d2)
        from .delta2.worker import main as run_worker
    else:
        from .worker import main as run_worker

    if os.environ.get("VOICEHOOK_HTTP_DISABLED", "") != "1":
        threading.Thread(target=_serve_http, daemon=True, name="vh-http").start()
        # Delta nach Neustart zurück in laufende Räume (redispatch.py), nur wo HTTP läuft
        _start_redispatch()
    run_worker()  # blocks until worker exits; `start` drains on SIGTERM


if __name__ == "__main__":
    main()
