"""27.11.: Herkunft je MCP-create_call. Die Programmklasse des anlegenden Clients geht als
Kampagne an das Raum-Etikett (funnel_store.room_source): "c-<client>" aus clientInfo.name,
"ua-<produkt>" aus dem ersten Token des User-Agent (stateless, altes Protokoll: clientInfo fehlt
beim tools/call). Nur Werte aus festen Listen, dazu prober/other/unknown; nie Freitext aus der
Anfrage (Fremdprüfung PR #1015: E-Mail, IP, Gerätename, Schlüssel gingen sonst durch)."""
from __future__ import annotations

import asyncio
import contextlib
import random
import sqlite3
import string

import pytest
from mcp import Client
from mcp_types import Implementation

from agent import admin_funnel, funnel_store, kundenlernen, mcp_server

from .test_bridge import _env, live_server  # noqa: F401  (_env ist autouse, live_server eine Fixture)

ALLOWED = (
    {"c-" + n for n in mcp_server.CAMPAIGN_CLIENTS}
    | {"ua-" + n for n in mcp_server.CAMPAIGN_UA_PRODUCTS}
    | {"c-prober", "ua-prober", "c-other", "ua-other", "c-unknown"}
)


def test_every_possible_value_passes_both_filters():
    """Endliche Menge; jeder Wert übersteht Funnel-Etikett (_norm_utm, sonst still "other")
    und PostHog-Filter (_text_ok) unverändert."""
    assert len(ALLOWED) < 100
    for v in ALLOWED:
        assert len(v) <= 40, v
        assert admin_funnel._norm_utm(v) == v, v
        assert kundenlernen._text_ok("campaign", v), v
    assert admin_funnel._norm_utm("c-" + "x" * 39) == "other"   # Positivkontrolle


def test_lists_cover_names_the_code_already_knows():
    for n in mcp_server._LOCAL_SHELL_CLIENTS:
        assert mcp_server.client_campaign(n) not in ("c-other", "c-unknown", "c-prober"), n
    for n in ("claude-ai", "claude.ai", "claude", "claude-code"):   # client_kind
        assert mcp_server.client_campaign(n) == "c-" + n
    assert mcp_server.client_campaign("Visual Studio Code - Insiders") == "c-visual-studio-code-insiders"


@pytest.mark.parametrize(("name", "want"), [
    ("claude-ai", "c-claude-ai"),
    ("opencode", "c-opencode"),
    ("Claude Code", "c-claude-code"),
    ("  Cursor  ", "c-cursor"),
    ("Roo Code", "c-roo-code"),
    ("mcp", "c-mcp"),
    ("mcpbeat", "c-prober"),                     # feste Prüfer-Liste
    ("mcp.market", "c-prober"),
    ("HostedMCPBot", "c-prober"),                # Wortteil
    ("my-directory-checker", "c-prober"),
    ("my_tool.v2-x", "c-other"),
    ("日本語", "c-other"),                        # etwas angegeben, nichts Erlaubtes
    ("---", "c-other"),
    ("x" * 200, "c-other"),
    # Befund 1: Freitext mit Personenbezug ergibt nie einen Teil der Eingabe
    ("user@example.com", "c-other"),
    ("10.0.0.5", "c-other"),
    ("192.168.1.20", "c-other"),
    ("Erika Muster's MacBook", "c-other"),
    ("", "c-unknown"),
    ("   ", "c-unknown"),
    (None, "c-unknown"),
])
def test_client_info_name_maps_to_class(name, want):
    assert mcp_server.client_campaign(name) == want


@pytest.mark.parametrize(("ua", "want"), [
    ("Claude-User", "ua-claude-user"),
    ("opencode/latest/2.1.2/cli", "ua-opencode"),
    ("node", "ua-node"),
    ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36", "ua-other"),
    ("python-httpx/0.27.0", "ua-python-httpx"),
    ("coda-agent-runtime/1.0", "ua-coda-agent-runtime"),
    ("ai-sdk/5.0.1 runtime/node", "ua-ai-sdk"),
    ("mcpbeat/0.1 (+https://example.org/bot)", "ua-prober"),
    ("SentinelOracle/0.1", "ua-prober"),
    ("mcptry.com/1", "ua-prober"),
    ("rokmcp-collector/2", "ua-prober"),
    ("ainet-probe", "ua-prober"),
    ("AgentRankProbe/1.0", "ua-prober"),
    ("BrickBlueBot/3", "ua-prober"),
    ("mcpwatch/0.3", "ua-prober"),
    ("codex-mcp-client/1.2.3", "ua-codex-mcp-client"),   # _LOCAL_SHELL_UA_PREFIXES
    ("my-own-tool/1.2.3", "ua-other"),          # nicht in der UA-Liste
    ("y" * 200 + "/1.0", "ua-other"),
    ("/1.0", "ua-other"),
    ("日本語/1.0", "ua-other"),
    # Befund 2: Umgehungen der früheren IP-/E-Mail-Prüfung
    ("someone@example.org/1.0", "ua-other"),
    ("192.168.1.20/1.0", "ua-other"),
    ("10.0.0.5.", "ua-other"),
    ("(1.2.3.4)", "ua-other"),
    ("user%40example.com/1", "ua-other"),
    ("user＠example.com/1", "ua-other"),        # Vollbreite-@
    ("2001:db8::1 scanner", "ua-other"),
    ("https://example.org/tool", "ua-other"),
    # Befund 3: Schlüssel, Hostnamen, Benutzernamen, Telefonnummern
    ("sk-live-abc123def456/1", "ua-other"),
    ("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxIn0/1", "ua-other"),
    ("inhaber-macbook.local/2", "ua-other"),
    ("+491701234567/1", "ua-other"),
    ("", "c-unknown"),
    ("   ", "c-unknown"),
    (None, "c-unknown"),
])
def test_user_agent_product_maps_to_class(ua, want):
    assert mcp_server.client_campaign("", ua) == want
    assert mcp_server.client_campaign(None, ua) == want


def test_order_client_info_then_user_agent():
    cc = mcp_server.client_campaign
    assert cc("Claude AI", "opencode/2.1.2") == "c-claude-ai"       # Listentreffer gilt
    assert cc("mcpbeat", "opencode/2.1.2") == "c-prober"            # Prüfer gilt
    assert cc("my-own-tool", "opencode/2.1.2") == "ua-opencode"     # nur other: UA ist besser
    assert cc("my-own-tool", "mcpwatch/1") == "ua-prober"
    assert cc("my-own-tool", "my-own-tool/1") == "c-other"          # UA auch nur other
    assert cc("my-own-tool", "") == "c-other"
    assert cc("", "my-own-tool/1") == "ua-other"
    assert cc(None, None) == "c-unknown"


@pytest.mark.parametrize("bad", [123, 1.5, b"opencode", b"\xff\x00", ["opencode"], {"a": 1}, object(), True])
def test_non_strings_never_raise(bad):
    """Befund 5: Nicht-Zeichenketten brechen create_call nicht ab und werden nie übernommen."""
    assert mcp_server.client_campaign(bad, bad) == "c-unknown"
    assert mcp_server.client_campaign(bad, "opencode/1") == "ua-opencode"
    assert mcp_server.client_campaign("opencode", bad) == "c-opencode"


def test_errors_inside_fall_back_to_unknown(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(mcp_server, "_campaign_class", boom)
    assert mcp_server.client_campaign("opencode", "opencode/1") == "c-unknown"

    class Ctx:   # weder session noch Request: kein Abbruch
        pass
    monkeypatch.undo()
    assert mcp_server._client_campaign(Ctx(), object()) == "c-unknown"


def test_property_result_is_always_from_the_finite_set():
    """Beliebige Eingaben (Zufall mit festem Startwert, dazu Bausteine aus den Listen, damit
    auch Beinahe-Treffer vorkommen): das Ergebnis liegt immer in ALLOWED."""
    rnd = random.Random(20261127)
    alphabet = string.printable + "äöüß＠日本語@:/%+()[]. -_\x00\u202e"
    words = (sorted(mcp_server.CAMPAIGN_CLIENTS | mcp_server.CAMPAIGN_UA_PRODUCTS | mcp_server.CAMPAIGN_PROBERS)
             + list(mcp_server.CAMPAIGN_PROBER_PARTS)
             + ["user@example.com", "10.0.0.5", "sk-live-abc123", "inhaber-macbook.local", "/", " ", "(+https://x.example)"])

    def text() -> object:
        k = rnd.random()
        if k < 0.05:
            return rnd.choice([None, 0, b"x", [], ""])
        if k < 0.5:
            return "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 60)))
        return "".join(rnd.choice(words + list(alphabet)) for _ in range(rnd.randint(1, 4)))
    seen = set()
    for _ in range(20000):
        got = mcp_server.client_campaign(text(), text())
        assert got in ALLOWED, got
        seen.add(got)
    # Positivkontrolle: der Zufall erreicht alle Arten von Ergebnis, nicht nur "other"
    assert {"c-other", "ua-other", "c-prober", "ua-prober", "c-unknown"} <= seen
    assert any(v.startswith("c-") and v[2:] in mcp_server.CAMPAIGN_CLIENTS for v in seen)
    assert any(v.startswith("ua-") and v[3:] in mcp_server.CAMPAIGN_UA_PRODUCTS for v in seen)


def _campaign(room: str) -> tuple[str, str] | None:
    conn = sqlite3.connect(str(funnel_store.db_path()))
    try:
        return conn.execute("SELECT source, campaign FROM room_source WHERE room = ?", (room,)).fetchone()
    finally:
        conn.close()


def _quiet(monkeypatch):
    monkeypatch.setattr(mcp_server.agent_call, "rate_error", lambda ip, trusted: None)


def test_create_call_writes_campaign_to_room_source(monkeypatch):
    _quiet(monkeypatch)
    out = mcp_server._create_call("1.1.1.1", "de", campaign=mcp_server.client_campaign("Claude AI"))
    assert _campaign(out["room"]) == ("create-call", "c-claude-ai")
    labels, _stages = funnel_store.read(0, 2e10)
    assert labels[out["room"]][:2] == ("create-call", "c-claude-ai")


def test_create_call_without_campaign_stays_empty(monkeypatch):
    """Aufruf ohne MCP-Kontext (heute nur Tests): Kampagne bleibt leer wie bisher."""
    _quiet(monkeypatch)
    out = mcp_server._create_call("1.1.1.1", "de")
    assert _campaign(out["room"]) == ("create-call", "")


@pytest.mark.parametrize(("mode", "info", "ua", "want"), [
    ("auto", Implementation(name="opencode", version="9.9.9"), "curl/9.9.9", "c-opencode"),
    ("auto", None, None, "c-mcp"),   # Standardname des MCP-Python-SDK
    ("auto", Implementation(name="Inhaber's MacBook", version="9.9.9"), "opencode/9.9.9 (x)", "ua-opencode"),
    ("auto", Implementation(name="user@example.com", version="9.9.9"), "10.0.0.5/9.9.9", "c-other"),
    # /mcp läuft stateless: im alten Protokoll steht clientInfo nur im initialize-Aufruf, beim
    # tools/call kennt der Server den Namen nicht mehr -> Klasse aus dem User-Agent.
    ("legacy", Implementation(name="opencode", version="9.9.9"), "opencode/9.9.9 (+https://x.example)",
     "ua-opencode"),
    ("legacy", Implementation(name="opencode", version="9.9.9"), "mcpbeat/9.9.9 (+https://x.example)",
     "ua-prober"),
    ("legacy", Implementation(name="opencode", version="9.9.9"), "someone@example.org/9.9.9", "ua-other"),
])
def test_mcp_tool_passes_client_name_without_version(live_server, monkeypatch, mode, info, ua, want):  # noqa: F811
    import httpx  # noqa: PLC0415
    from mcp.client.streamable_http import streamable_http_client  # noqa: PLC0415

    _quiet(monkeypatch)

    async def go():
        kw = {"client_info": info} if info is not None else {}
        async with contextlib.AsyncExitStack() as stack:
            target = f"{live_server}/mcp"
            if ua is not None:
                http = await stack.enter_async_context(httpx.AsyncClient(headers={"user-agent": ua}))
                target = streamable_http_client(target, http_client=http)
            c = await stack.enter_async_context(Client(target, mode=mode, **kw))
            res = await c.call_tool("create_call", {"lang": "en"})
            assert not res.is_error, res.content
            return res.structured_content
    out = asyncio.run(go())
    src, cmp = _campaign(out["room"])
    assert src == "create-call" and cmp == want and cmp in ALLOWED
    assert "campaign" not in out and cmp not in str(out)   # Antwort des Werkzeugs unverändert


@pytest.mark.parametrize("name", ["LlamaIndex", "chatbot-ui", "Botpress", "robotics-lab", "bottle",
                                  "Deep Research", "frank", "my-checkout-agent", "watchOS-agent"])
def test_real_programs_are_not_counted_as_prober(name):
    assert mcp_server.client_campaign(name, "") == "c-other"


def test_huge_input_is_capped():
    import time
    t0 = time.perf_counter()
    assert mcp_server.client_campaign(" x" * 2_000_000, "Xé" * 1_300_000) in ("c-other", "ua-other")
    assert time.perf_counter() - t0 < 0.2
