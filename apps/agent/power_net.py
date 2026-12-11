"""SSRF-Schutz für Gateway-Adressen aus dem Konto (power.py, account_power.py; Review PR 819).

Eine Konto-Adresse ist fremde Eingabe: der Worker darf damit nie interne Dienste erreichen.
  * statisch (check_static): nur https, Port 443 (oder keiner), keine Zugangsdaten in der URL, Host da;
    ein IP-Literal muss global sein.
  * aufgelöst (check_url): jede Adresse des Hosts muss global sein. Gesperrt: Loopback, Link-Local
    (169.254/16, fe80::/10, Metadaten-Dienste), private Netze (RFC1918, CGNAT 100.64/10, ULA fc00::/7),
    Multicast, reservierte/unspezifizierte Adressen, IPv4-mapped IPv6 davon, und die Adressen der Box
    selbst (eigener Hostname + VOICEHOOK_BOX_IPS, Komma-Liste).
  * bei jeder Verbindung (session(guard=True)): aiohttp-Resolver, der dieselbe Prüfung auf die
    Antwort anwendet, die aiohttp tatsächlich benutzt (Schutz gegen DNS-Rebinding zwischen Prüfung und
    Verbindung). Weiterleitungen folgen die Power-Clients nie (allow_redirects=False).
Adressen aus der Env (Betreiber) gelten als vertrauenswürdig und laufen ohne diesen Schutz.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import os
import socket
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

ENV_BOX_IPS = "VOICEHOOK_BOX_IPS"
_BOX: dict[str, set[str]] = {}


def box_ips() -> set[str]:
    """Eigene Adressen der Box (Hostname-Auflösung einmal je Prozess) plus VOICEHOOK_BOX_IPS."""
    if "host" not in _BOX:
        found: set[str] = set()
        with contextlib.suppress(OSError):
            for info in socket.getaddrinfo(socket.gethostname(), None):
                found.add(str(info[4][0]).split("%")[0])
        _BOX["host"] = found
    extra = {x.strip() for x in os.environ.get(ENV_BOX_IPS, "").split(",") if x.strip()}
    return _BOX["host"] | extra


def ip_blocked(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
    except ValueError:
        return True
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (not ip.is_global or ip.is_multicast or ip.is_loopback or ip.is_link_local or ip.is_private
            or ip.is_reserved or ip.is_unspecified):
        return True
    return str(ip) in box_ips()


def check_static(url: str) -> str | None:
    """None = Form ok, sonst Grund."""
    try:
        u = urlparse(url or "")
        port = u.port
    except ValueError:
        return "url_ungueltig"
    if u.scheme != "https":
        return "nur_https"
    if not u.hostname:
        return "kein_host"
    if u.username or u.password:
        return "zugangsdaten_in_url"
    if port not in (None, 443):
        return "nur_port_443"
    with contextlib.suppress(ValueError):
        ipaddress.ip_address(u.hostname)
        return "adresse_gesperrt" if ip_blocked(u.hostname) else None
    return None


def _resolve(host: str) -> list[str]:
    return [str(i[4][0]) for i in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)]


# Tests ersetzen die Auflösung (kein DNS im Test)
resolver: dict[str, Callable[[str], list[str]]] = {"fn": _resolve}


def check_resolved(url: str) -> str | None:
    """Statisch + alle aufgelösten Adressen global. Nicht auflösbar = gesperrt (fail-closed)."""
    why = check_static(url)
    if why:
        return why
    host = urlparse(url).hostname or ""
    try:
        addrs = resolver["fn"](host)
    except OSError:
        return "nicht_aufloesbar"
    if not addrs:
        return "nicht_aufloesbar"
    return "adresse_gesperrt" if any(ip_blocked(a) for a in addrs) else None


async def check_url(url: str) -> str | None:
    return await asyncio.to_thread(check_resolved, url)


def _guarded_resolver() -> Any:
    from aiohttp.abc import AbstractResolver
    from aiohttp.resolver import ThreadedResolver

    class GuardedResolver(AbstractResolver):
        def __init__(self) -> None:
            self._inner = ThreadedResolver()

        async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> list:
            res = await self._inner.resolve(host, port, family)
            if not res or any(ip_blocked(str(r["host"])) for r in res):
                raise OSError(f"power: gesperrte Adresse für {host}")
            return res

        async def close(self) -> None:
            await self._inner.close()

    return GuardedResolver()


def session(guard: bool) -> Any:
    """aiohttp-Sitzung für Power-Clients; guard=True: jede DNS-Antwort wird geprüft."""
    import aiohttp

    if not guard:
        return aiohttp.ClientSession()
    return aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=_guarded_resolver()))
