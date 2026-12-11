"""Stehende monotonic-Uhr für Module, die `import time` nutzen (z. B. agent.bridge).

    clock = FrozenMonotonic()
    monkeypatch.setattr(bridge, "time", clock)
    clock.t += 15          # Zeit vergeht nur, wenn der Test sie vorschiebt

time.time, time.strftime usw. bleiben echt. Zweck: Altersgrenzen und Fenster (Erinnerung nach
15 s, Idle-Guard) hängen nur an den Verschiebungen im Test, nicht an der
Laufzeit der HTTP-Aufrufe. Unter CI-Last (devbox, Load ~100) waren Echtzeit-Fenster von 0,3 s
bzw. "14 s + Latenz < 15 s" die Ursache mehrerer Wackler (22.10.)."""

from __future__ import annotations

import time as _time


class FrozenMonotonic:
    def __init__(self) -> None:
        self.t = _time.monotonic()

    def monotonic(self) -> float:
        return self.t

    def __getattr__(self, name: str):  # noqa: ANN204
        return getattr(_time, name)
