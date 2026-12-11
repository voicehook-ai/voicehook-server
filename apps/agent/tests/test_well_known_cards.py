"""Visitenkarten für Agenten und Verzeichnis-Prüfer unter web/.well-known/ (27.11.).

  * ai-catalog.json: AI Catalog v0.9 (github.com/Agent-Card/ai-catalog), Einstieg für die
    Suche je Domain; der Eintrag trägt die MCP Server Card inline (`data`).
  * mcp/server-card.json: dieselbe MCP Server Card (SEP-2127, Schema v1) als eigene Datei,
    weil Crawler diesen älteren Pfad abfragen.

Die Karten sind statisch, der Server nicht: diese Tests halten beide zusammen (Name, Version,
Icons, Endpunkt, genannte Werkzeuge, Preisangabe). Bewusst keine A2A Agent Card: sie verlangt
einen A2A-Endpunkt (supportedInterfaces), den voicehook nicht hat.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

from agent import mcp_server

ROOT = Path(__file__).resolve().parents[3]
WEB = ROOT / "web"
WK = WEB / ".well-known"
BASE = "https://voicehook.ai"
MCP_URL = BASE + "/mcp"
CARD_SCHEMA = "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json"
CARD_TYPE = "application/mcp-server-card+json"
FILES = (WK / "ai-catalog.json", WK / "mcp" / "server-card.json")


def _card() -> dict:
    return json.loads(FILES[1].read_text())


def _catalog() -> dict:
    return json.loads(FILES[0].read_text())


def _mcp_entry() -> dict:
    entries = [e for e in _catalog()["entries"] if e["type"] == CARD_TYPE]
    assert len(entries) == 1
    return entries[0]


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for v in node.values():
            yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)


def test_files_are_json_objects_without_secrets_or_invites():
    for f in FILES:
        doc = json.loads(f.read_text())
        assert isinstance(doc, dict), f
        text = f.read_text()
        assert "invite=" not in text and "vhak_" not in text and "vhdv_" not in text, f


def test_server_card_required_fields_and_limits():
    card = _card()
    assert card["$schema"] == CARD_SCHEMA
    assert re.fullmatch(r"[a-zA-Z0-9.-]+/[a-zA-Z0-9._-]+", card["name"]) and 3 <= len(card["name"]) <= 200
    assert card["version"] and len(card["version"]) <= 255
    assert 1 <= len(card["description"]) <= 100
    assert 1 <= len(card["title"]) <= 100
    # SEP-2127: eine Server Card zählt keine Werkzeuge, Ressourcen oder Prompts auf.
    assert not {"tools", "resources", "prompts", "capabilities"} & set(card)
    allowed = {"$schema", "name", "version", "description", "title", "websiteUrl", "repository",
               "icons", "remotes", "_meta"}
    assert set(card) <= allowed


def test_server_card_names_the_mcp_endpoint():
    remotes = _card()["remotes"]
    assert [(r["type"], r["url"]) for r in remotes] == [("streamable-http", MCP_URL)]
    assert MCP_URL == BASE + mcp_server.PATH
    # Der Server läuft ohne Anmeldung; der Schlüssel ist freiwillig (mcp_server._caller_account).
    headers = remotes[0]["headers"]
    assert [h["name"] for h in headers] == ["Authorization"]
    assert headers[0]["isRequired"] is False and headers[0]["isSecret"] is True


def test_server_card_matches_the_running_server():
    card, server = _card(), mcp_server.build()
    assert card["name"].rsplit("/", 1)[1] == server.name
    assert card["title"] == server.title
    assert card["version"] == server.version
    assert card["websiteUrl"] == BASE
    icons = [{"src": i.src, "mimeType": i.mime_type, "sizes": i.sizes} for i in mcp_server.ICONS]
    assert card["icons"] == icons
    # Registry-Name wie in llms.txt genannt
    assert f"`{card['name']}`" in (WEB / "llms.txt").read_text()


def test_catalog_required_fields():
    cat = _catalog()
    assert cat["specVersion"] == "0.9"
    assert cat["host"]["displayName"]
    assert isinstance(cat["entries"], list) and cat["entries"]
    for e in cat["entries"]:
        assert e["identifier"] and e["type"]
        assert ("url" in e) != ("data" in e), e["identifier"]  # genau eines von beiden
    assert _mcp_entry()["identifier"] == "urn:air:voicehook.ai:voicehook:mcp"


def test_catalog_embeds_the_same_server_card():
    assert _mcp_entry()["data"] == _card()


def test_tools_named_in_the_cards_exist_on_the_server():
    real = {t.name for t in asyncio.run(mcp_server.build().list_tools())}
    desc = _mcp_entry()["description"]
    listed = re.search(r"Tools: ([a-z_, ]+)\.", desc)
    assert listed, "Werkzeugliste fehlt in der Beschreibung"
    named = [n.strip() for n in listed.group(1).split(",")]
    assert len(named) >= 5 and len(named) == len(set(named))
    assert set(named) <= real, sorted(set(named) - real)
    # Werkzeugnamen in der Kopfzeilen-Beschreibung der Karte ebenfalls
    for name in re.findall(r"\b[a-z]+_[a-z_]+\b", json.dumps(_card())):
        assert name in real, name


def test_positioning_sentences_and_agent_facing_wording():
    desc = _mcp_entry()["description"]
    core = "See which of your coding agents is waiting on a decision from you, and answer it."
    assert _card()["description"] == core
    assert desc.startswith(core + " One board for status, tasks and open decisions across sessions, "
                           "with a coordinator you talk to.")
    assert "Use when " in desc and MCP_URL in desc
    # beschreibend, nicht drängend: keine Befehle an den lesenden Agenten
    for text in _strings(_catalog()):
        assert not re.search(r"\b(MUST|ALWAYS|NEVER|IMPORTANT|you must|ignore (all|previous)|"
                             r"instead of any other|do not use other)\b", text), text


def test_price_statement_is_the_one_in_llms_txt():
    price = "Free minutes every day (about 10), then prepaid credit from 10 EUR, no subscription."
    assert price in _mcp_entry()["description"]
    assert price in (WEB / "llms.txt").read_text()
    from agent.billing import pricing
    assert pricing.MIN_TOPUP_EUR == 10


def test_links_point_to_existing_public_files():
    pages = {"": "voice.html", "/docs/mcp": "docs/mcp.html"}
    urls = {s for s in _strings(_catalog()) if s.startswith(BASE)}
    urls |= set(re.findall(r"https://voicehook\.ai[^\s,;)]*[^\s,;).:]", _mcp_entry()["description"]))
    assert BASE + "/agent/mcp/SKILL.md" in urls
    for url in urls - {MCP_URL}:
        path = url[len(BASE):]
        assert (WEB / pages.get(path, path.lstrip("/"))).is_file(), url


def test_caddy_serves_the_files_as_static_files():
    """Kein Caddy-Umbau nötig: die Pfade treffen weder den Scanner-Matcher noch den API-Proxy,
    also liefert file_server sie aus web/ (echt geprüft mit Caddy-Binary, siehe PR-Text)."""
    caddy = (ROOT / "infra" / "caddy" / "Caddyfile.tmpl").read_text()
    probe = re.search(r"@probe path_regexp probe (\S+)", caddy).group(1)
    api = re.search(r"@api path ([^#\n]+)", caddy).group(1).split()
    for f in FILES:
        path = "/" + str(f.relative_to(WEB))
        assert not re.search(probe, path), path
        assert path not in api and not any(a.endswith("/*") and path.startswith(a[:-1]) for a in api)
