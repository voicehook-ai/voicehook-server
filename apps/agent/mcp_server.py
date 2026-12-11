"""Remote-MCP-Server der Agent-Brücke: POST /mcp (Streamable HTTP, stateless).

Warum: ein Claude-Plugin oder ein Custom Connector (claude.ai, Claude Desktop, Claude
Code) spricht MCP statt curl. Dann schickt kein Plugin einen Wert vom Rechner des Nutzers
an den Server: die Einladungs-URL ist eine Capability-URL und kommt als Tool-Argument,
`join` gibt einen kurzlebigen Session-Handle zurück, alle anderen Tools nehmen ihn als
Argument `session`. Keine MCP-Verbindungs-Session (stateless), kein OAuth (kein Konto-
bezug), keine Header. Einzige Ausnahme: create_call liest einen optionalen Agenten-Schlüssel
(Authorization: Bearer vhak_/vhdv_) als Ersteller-Konto des Raums (_caller_account).

Gleiche Logik wie /api/bridge/* (bridge_routes: join_session, next_payload, say_text,
send_topic, add_activity, leave_session), gleiche Limits und Wächter. Unterschiede:
  * join verlangt IMMER eine gültige HMAC-Einladung (keine Übergangsfrist)
  * `next` wartet höchstens NEXT_MAX_S (claude.ai bricht Tool-Aufrufe nach 240 s ab)
    und schickt alle PROGRESS_EVERY_S eine Progress-Notification als Keepalive
  * nach `leave` ist der Handle ungültig (auch `next` meldet "unknown or expired session")

Datenschutz: der Handle steht im JSON-Body, nie in URL oder Header; Caddy und
uvicorn.access loggen keinen Body. Fehlermeldungen enthalten den Handle nie, und das
SDK loggt bei Argumentfehlern nur Feldnamen.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import time
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import HTTPException
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import Icon, ToolAnnotations
from pydantic import BaseModel, Field, ValidationError

from . import agent_call, bridge, bridge_routes, cards, chip, datachannel, vocab
from . import lang as call_lang
from .billing_routes import client_ip
from .bridge_routes import (
    ActivityRequest,
    CallMeRequest,
    DataRequest,
    DecideRequest,
    JoinRequest,
    LeaveRequest,
    NotifyMeRequest,
    RelayActivityRequest,
    RelayDecideRequest,
    RelayShowRequest,
    RelayStatusRequest,
    RelayTokenRequest,
    SayRequest,
    SendRequest,
    ShowRequest,
    UiRequest,
    add_activity,
    apply_ui,
    bridge_decisions,
    call_me_item,
    decide_item,
    join_session,
    leave_session,
    mint_helper_credential,
    next_payload,
    notify_me_item,
    relay_activity_line,
    relay_decide,
    relay_next,
    relay_show,
    relay_status,
    resolve_session,
    say_text,
    send_topic,
    show_card,
)
from .bridge_routes import send_data as send_data_
from .context import WHICH_PATH_FACT
from .slug import gen_slug

logger = logging.getLogger("voicehook.mcp")

PATH = "/mcp"
# Lese-Regel (lesewache.py): ein OFFENES `next` gilt als Lesen (read_s = 0), ein langer Long-Poll erfüllt die
# Regel also schon. Deshalb bleibt es bei 45/50 (Auflage #1127: die Kürzung brachte nur mehr leere Rückläufe).
NEXT_MAX_S = 50.0          # claude.ai/Desktop: 240 s je Tool-Aufruf; Claude Code: 5 min ohne Progress
NEXT_ACCEPT_MAX_S = NEXT_MAX_S
NEXT_DEFAULT_S = 45.0
PROGRESS_EVERY_S = 10.0    # Keepalive während `next` wartet

# Server-Icon (Navy, Marke voicehook) für Connector-Listen; ausgeliefert aus web/brand/.
ICONS = [
    Icon(src="https://voicehook.ai/brand/voicehook-icon.svg", mime_type="image/svg+xml", sizes=["any"]),
    Icon(src="https://voicehook.ai/brand/voicehook-icon.png", mime_type="image/png", sizes=["1024x1024"]),
]

# Directory-Checkliste (17.10.): Server-Text und Tool-Beschreibungen sagen nur, was ein Tool tut,
# nimmt und zurückgibt. Verhaltensregeln für den Agenten stehen im Skill (skills/voicehook-join-mcp).
# Einstieg (Produktentscheidung 27.11.): Produktivitäts-Harness für Coding-Agenten, Stimme ist der Bedienweg.
# Der Absatz "A call is useful when" beschreibt, wann ein Call hilft, und nennt die Kosten mit
# den Werten aus freetier.py (rund 10 Minuten) und web/llms.txt (Guthaben ab 10 EUR, kein Abo).
INSTRUCTIONS = (
    "voicehook.ai is a productivity harness for coding agents: the person sees which of their "
    "coding agents is waiting on a decision and answers it. One board for status, tasks and "
    "open decisions across sessions, with a coordinator the person talks to. Voice is how it "
    "is operated, as a voice channel between the person and the agent: the person talks in a "
    "browser call, the agent takes part through these tools. A voicebot in the call speaks the "
    "agent's messages to the person and passes on what the person says as text. "
    "create_call starts a new call and returns a link for the person; join connects the agent "
    "to a call and returns a `session` handle that every other tool takes. next returns the "
    "next event in the call (what the person said, decisions, the call ending); say speaks "
    "text; status, activity, show and decide fill the call page (status board, activity feed, "
    "cards, Decision Board); leave ends the agent's part in the call. The status board shows "
    "progress; questions the person decides (yes/no, A/B, approvals, picking a value) are what "
    "the Decision Board is for, with buttons and an answer event. "
    + WHICH_PATH_FACT + " "
    "A call is useful when the agent is waiting on a decision from the person, when several "
    "agent sessions run in parallel and the person has to keep track of which one needs them, "
    "or when the person is away from the terminal. The agent suggests it; a call starts only "
    "if the person agrees. Cost: free minutes every day (about 10) without an account, after "
    "that prepaid credit from 10 EUR, no subscription; the person pays, never the agent. "
    "Usage guide: https://voicehook.ai/agent/mcp/SKILL.md."
)


@contextlib.asynccontextmanager
async def _errors(tool: str) -> AsyncIterator[None]:
    """Jeder Fehler eines Tools wird ein ToolError mit fester Meldung, nie mit Inhalt:
    HTTP-Fehler der Brücke -> "<status>: <detail>" (Details enthalten weder Handle noch
    Text), Validierungsfehler -> nur Feldnamen, alles andere -> "500: internal error" und
    eine Logzeile nur mit Tool-Name und Fehlerklasse (Produktregel 09.10.: keine
    Gesprächsinhalte im Log, auch nicht in Tracebacks; das SDK loggte sonst die
    Exception samt Meldung)."""
    try:
        yield
    except ToolError:
        raise
    except HTTPException as e:
        raise ToolError(f"{e.status_code}: {e.detail}") from None
    except ValidationError as e:
        fields = sorted({".".join(str(p) for p in err["loc"]) for err in e.errors()})
        raise ToolError(f"400: invalid arguments: {', '.join(fields)}") from None
    except Exception as e:  # noqa: BLE001
        logger.warning("[mcp] tool=%s failed: %s", tool, type(e).__name__)
        raise ToolError("500: internal error") from None


NO_SESSION_MSG = "404: unknown or expired bridge session"
# notify_me ohne Call und ohne erkannten Schlüssel (Team 08.12.: der Connector trägt keinen Schlüssel, die
# feste 404 sagte nicht, was fehlt). Derselbe Text für "kein Header" und "ungültiger Schlüssel": kein Hinweis,
# ob es einen Schlüssel oder ein Konto gibt. Kein Raum im Spiel, also nichts über Räume zu verraten.
NOTIFY_NEEDS_KEY = ("notify_me without a call needs your account's agent key on THIS connection (HTTP header "
                    "Authorization: Bearer vhak_...; an environment variable does not reach the server). "
                    "Without a key: join a call first and pass its `session`.")
# `session` sieht aus wie ein Raumname (nur das Format, nie ob es den Raum gibt)
SESSION_IS_ROOM = ("`session` is the handle returned by join, not a room name. For a call you created with "
                   "create_call pass it as `room` (needs your account's agent key on this connection); "
                   "without any call leave both out.")
_ROOMLIKE = re.compile(r"[a-z]+(?:-[A-Za-z0-9]+){2,5}")


async def _session(handle: str) -> bridge.Session:
    s = await resolve_session(handle)
    if s.ended and s.end_reason == "left":
        # Nach leave ist der Handle ungültig (nicht nur "beendet").
        raise ToolError(NO_SESSION_MSG)
    return s


# payload mit Typ im inputSchema (Directory-Portal 17.10.: ohne type abgelehnt); Reihenfolge
# wie bisher bei Any: dict/list bleiben dict/list, True bleibt bool.
JsonValue = dict[str, Any] | list[Any] | str | int | float | bool | None

# Inhalts- und Handle-Felder ohne Schema-Grenzen: ein Schemafehler des SDK zitiert den
# abgelehnten Wert in der Fehlermeldung. Längen prüfen die Request-Modelle der Brücke,
# deren Fehler _errors auf Feldnamen reduziert.
Handle = Annotated[str, Field(description="The `session` value returned by join.")]
HelperCredential = Annotated[str, Field(
    description="Helper credential `token` from helper_credential or POST /api/helper/credential.")]
HelperName = Annotated[str, Field(
    description="Name of this helper session, 1-40 chars (shown on the call page as `from`).")]


# Kontext und Folgefragen je Eintrag (entrymeta.py, CLI voicehook-agent 0.21.4): Feldnamen wie
# die CLI. Grenzen prüft entrymeta (422 mit klarer Meldung), hier nur die Form.
class FaqPair(BaseModel):
    q: str = Field(description="A likely follow-up question of the person, max 200 chars.")
    a: str = Field(description="The prepared answer, max 200 chars.")


class ItemMeta(BaseModel):
    context: str | None = Field(None, description="Background of this entry for the voicebot "
                                                  "(what, why, current state), max 2000 chars.")
    faq: list[FaqPair] | None = Field(None, description="Up to 3 likely follow-up questions "
                                                        "with prepared answers.")


class BoardMeta(BaseModel):
    doing: ItemMeta | None = Field(None, description="Background of `doing`.")
    open: list[ItemMeta] | None = Field(None, description="Background per open item, same order as `open`.")
    done: list[ItemMeta] | None = Field(None, description="Background per done item, same order as `done`.")


META_FACT = ("Per entry hidden background for the voicebot, never shown on the page: context "
             "(max 2000 chars) and faq (up to 3 follow-up questions with prepared answers). Without "
             "context and 3 faq on an entry the result carries `warnings` (no error).")
EntryContext = Annotated[str | None, Field(
    description="Hidden background of this entry for the voicebot (what, why, current state), "
                "max 2000 chars, never shown on the page.")]
EntryFaq = Annotated[list[FaqPair] | None, Field(
    description="Up to 3 likely follow-up questions with prepared answers [{q, a}] (max 200 chars "
                "each), hidden, for the voicebot.")]
GoalRef = Annotated[int | str | None, Field(
    description="Optional goal of this entry: number or title of a goal of the account (0 or empty = no "
                "goal). Unknown goals are ignored. Without it the entry inherits the goal of your last "
                "status (helpers: no inheriting).")]
DecideFaq = Annotated[list[FaqPair] | None, Field(
    description="Up to 3 likely follow-up questions with prepared answers [{q, a}] (max 200 chars "
                "each), hidden, for the voicebot. Without context and 3 faq the result carries "
                "`warnings`.")]


class EvidenceItem(BaseModel):
    label: str = Field(..., description="What it proves, max 80 chars (e.g. 'All 412 tests green').")
    url: str | None = Field(None, description="Optional http(s) link (PR, CI run, live page).")


CardType = Annotated[str | None, Field(
    description="decision (default) or done: a completion report ('work finished') with title, summary, "
                "evidence, live, ask instead of question/options; the person only marks it Seen, no decision.")]
DoneTitle = Annotated[str | None, Field(
    description="card_type done: what is finished, one whole sentence, max 160 chars, no bare numbers.")]
DoneSummary = Annotated[str | None, Field(description="card_type done: short report, max 600 chars.")]
DoneEvidence = Annotated[list[EvidenceItem] | None, Field(
    description="card_type done: up to 5 proofs [{label, url?}], url only http(s).")]
TtlS = Annotated[float | None, Field(
    description="Optional: seconds until this card is hidden from the board if it is still open "
                "(or answered). Omit it and the card stays until it is answered or your session ends; "
                "never set a default.")]
DoneLive = Annotated[bool | None, Field(description="card_type done: true = it is live (marked on the card).")]
DoneAsk = Annotated[str | None, Field(
    description="card_type done: optional follow-up question (one sentence ending with ?), answered in a "
                "text field next to Seen.")]
DONE_FACT = (" card_type done = completion report instead of a question: title (whole sentence, max 160), summary "
             "(max 600), evidence [{label, url?}] (max 5, http(s) only), live (bool), ask (optional follow-up "
             "question); no question/options/recommend/context/faq (422). The server shows the single button Seen; "
             "it never counts as an open decision. Same sender and same title while unseen updates that card. "
             "When the person marks it, `next` gets {type: decision, card_type: done, id, number, verdict: seen, "
             "title, text? (answer to ask), by, answered_by, answered_via, answered_by_label}.")


def _evidence_list(ev: list[EvidenceItem] | None) -> list[dict] | None:
    return None if ev is None else [e.model_dump(exclude_none=True) for e in ev]


def _faq_list(faq: list[FaqPair] | None) -> list[dict] | None:
    return None if faq is None else [f.model_dump() for f in faq]


def _board_meta(meta: BoardMeta | None) -> dict | None:
    return None if meta is None else meta.model_dump(exclude_none=True)

_RW = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False,
                      open_world_hint=True)
# say (overwrite/revise verwirft noch nicht gesprochene says) und decide (delete): ändern oder
# löschen Daten im Call, deshalb destructive_hint (Directory-Checkliste).
_REPLACES = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False,
                            open_world_hint=True)

# join-context ohne Verhaltenstexte (instructions, first_actions, rules): die stehen im Skill.
_CONTEXT_FACTS = ("lang", "mode", "functions", "skill_url", "status_every")
WAITING_FACT = "The person has not opened the link yet."
LEFT_FACT = "The person left the call; it stays open about {grace} s for them to come back."
EMOJI_FACT = "An emoji shown on the agent's chip in the call, from the listed set."


def _waiting_fact(reason: str | None) -> str:
    if reason == "left":
        from . import humans  # noqa: PLC0415

        return LEFT_FACT.format(grace=int(humans.no_human_seconds()))
    return WAITING_FACT


def _facts(ctx: dict[str, Any]) -> dict[str, Any]:
    return {k: ctx[k] for k in _CONTEXT_FACTS if k in ctx}


# Harte Regel in create_call, join und next (Produktentscheidung 21.10., Auftrag B): MCP-Agenten beendeten
# nach waiting_for_human den Turn und schliefen ein. Bewusste Ausnahme von der Directory-
# Checkliste (17.10.), nur für genau diesen Satz (tests/test_mcp_directory.py).
JOIN_STAY_RULE = ("Hard rule: after create_call, show share_text to your user as text first, then "
                  "call join at once and repeat it until it returns `session` (or start a background "
                  "job that joins over the HTTPS bridge and wakes you); never end your turn before "
                  "that. Then keep calling next in a loop.")

# Lokaler Client mit Shell erkannt (Produktentscheidung 21.10., Auftrag C, erweitert auf weitere lokale
# Clients): Hinweis auf die CLI, deren Hintergrund-Prozess die Präsenz hält. Commit = gepinnter
# Stand aus web/agent/REFERENCE.md (Test gleicht ab). Cloud/Sandbox (Entrypoint remote) und
# claude.ai/Claude Desktop (Anthropic-Egress, keine Shell) bekommen keinen Hinweis.
CLI_PIN = "c1b941a81a96b2798acb11be568a0ba3d89b734d"
CLI_INSTALL = f"uv tool install git+https://github.com/voicehook-ai/voicehook-agent@{CLI_PIN}"
LOCAL_CLI_HINT = ("Local MCP client with a shell detected (e.g. Claude Code, Cursor, VS Code, Codex "
                  "CLI). The voicehook-agent CLI keeps the agent in the call from a background "
                  "process, also between turns. Install (only with the user's OK): "
                  f"{CLI_INSTALL} ; guide: https://voicehook.ai/agent/REFERENCE.md "
                  "(Optional: the voicehook-agent CLI). Cloud or sandbox sessions stay on MCP.")
# CLAUDE_CODE_ENTRYPOINT im User-Agent "claude-code/<ver> (<entrypoint>, ...)": ohne lokale Shell
# bzw. ohne WebRTC (remote = Claude Code im Web, Sandbox).
_NOT_LOCAL_ENTRYPOINTS = ("remote", "claude-in-teams", "bench", "github-action",
                          "claude-code-github-action")  # CI-Runner: keine lokale Präsenz
# Weitere lokale Clients mit Shell/Terminal-Tool, erkannt am MCP clientInfo.name (exakt,
# kleingeschrieben). Nur belegte Namen; unbekannt oder unsicher = kein Hinweis.
# Quellen (Stand 21.10.2026): Quellcode = initialize im Client-Repo; Apify-Index =
# github.com/apify/mcp-client-capabilities src/mcp_client_capabilities/mcp-clients.json
# (aus echten initialize-Mitschnitten).
_LOCAL_SHELL_CLIENTS = frozenset({
    "cursor-vscode",                     # Cursor (Apify-Index)
    "windsurf-client", "windsurf",       # Windsurf Editor (Apify-Index)
    "visual studio code",                # VS Code Copilot: mcpServerRequestHandler.ts, productService.nameLong
    "visual studio code - insiders",     # dto. Insiders-Build (nameLong)
    "visual-studio-code",                # VS Code, ältere Builds (Apify-Index)
    "cline",                             # cline/cline apps/vscode/src/services/mcp/McpHub.ts
    "roo code", "roo-code",              # RooCodeInc/Roo-Code src/services/mcp/McpHub.ts; Apify-Index
    "continue-client",                   # continuedev/continue core/context/mcp/MCPConnection.ts
    "continue-cli-client",               # continuedev/continue extensions/cli/src/services/MCPService.ts
    "zed",                               # zed-industries/zed crates/context_server/src/context_server.rs
    "codex-mcp-client",                  # openai/codex codex-rs/codex-mcp/src/rmcp_client.rs
    "gemini-cli-mcp-client",             # google-gemini/gemini-cli packages/core/src/tools/mcp-client.ts
    "opencode",                          # sst/opencode packages/core/src/mcp/client.ts
    "kilo", "kilo-code",                 # Kilo-Org/kilocode packages/opencode/src/mcp/index.ts; Apify-Index
    "goose-cli", "goose-desktop",        # block/goose crates/goose/src/agents/agent.rs (GoosePlatform)
    "goose",                             # Goose, ältere Builds (Apify-Index)
    "github-copilot-developer",          # GitHub Copilot CLI (Apify-Index)
    "q-dev-cli",                         # Amazon Q Developer CLI (Apify-Index)
})
# Codex sendet zusätzlich den User-Agent "codex-mcp-client/<ver>" (codex-rs/rmcp-client/src/utils.rs).
_LOCAL_SHELL_UA_PREFIXES = ("codex-mcp-client/",)


def client_kind(*, user_agent: str = "", client_name: str = "", ip: str = "") -> str:
    """"claude_code_local" | "claude_code_cloud" | "claude_ai" | "local_shell" | "other". Nur im
    Speicher, nie geloggt. claude_ai = Anthropic-Egress (claude.ai, Claude Desktop, Connector-Proxy)
    oder clientInfo claude-ai. local_shell = anderer lokaler Client mit Shell (_LOCAL_SHELL_CLIENTS);
    Anthropic-Egress geht vor (Remote-Connector, keine Shell)."""
    ua = (user_agent or "").strip().lower()
    name = (client_name or "").strip().lower()
    if ua.startswith("claude-code/") or name == "claude-code":
        entry = ua.partition("(")[2].partition(")")[0].split(",")[0].strip() if "(" in ua else ""
        if entry in _NOT_LOCAL_ENTRYPOINTS or entry.startswith("sdk-"):
            return "claude_code_cloud"
        return "claude_code_local"
    if name in ("claude-ai", "claude.ai", "claude") or (ip and bridge.egress_trusted(ip)):
        return "claude_ai"
    if name in _LOCAL_SHELL_CLIENTS or ua.startswith(_LOCAL_SHELL_UA_PREFIXES):
        return "local_shell"
    return "other"


def wants_cli_hint(kind: str) -> bool:
    """CLI-Hinweis nur für lokale Clients mit Shell."""
    return kind in ("claude_code_local", "local_shell")


def _client_kind(ctx: Context, request: Any, ip: str) -> str:
    ua = ""
    with contextlib.suppress(Exception):
        ua = request.headers.get("user-agent", "") if request is not None else ""
    name = ""
    with contextlib.suppress(Exception):  # clientInfo: Envelope (2026-07-28+) oder initialize
        info = ctx.session.client_params.client_info
        name = info.name or ""
    return client_kind(user_agent=ua, client_name=name, ip=ip)


_CAMPAIGN_BAD = re.compile(r"[^a-z0-9_.-]+")


def _campaign_token(value: str) -> str:
    """Vergleichsform eines Namens: Kleinbuchstaben, alles außer [a-z0-9_.-] und jede Folge
    von "-" zu einem "-", Ränder ohne "-". Nur zum Nachschlagen, wird nie gespeichert."""
    return re.sub(r"-+", "-", _CAMPAIGN_BAD.sub("-", value.strip().lower())).strip("-")


# Programmklassen für die Funnel-Kampagne von create_call: feste Listen, kein Freitext.
# clientInfo.name (Präfix "c-"): verbreitete MCP-Clients, dazu alle Namen, die client_kind und
# _LOCAL_SHELL_CLIENTS schon kennen, und "mcp" (Standardname des MCP-Python-SDK).
CAMPAIGN_CLIENTS = frozenset({
    "claude-ai", "claude.ai", "claude", "claude-code", "codex", "codex-cli", "cursor", "cursor-vscode",
    "opencode", "vscode", "visual-studio-code", "windsurf", "cline", "roo-code", "gemini-cli",
    "goose", "zed", "continue", "mcp-inspector", "mcp-remote", "librechat", "chatgpt",
    "openai-mcp", "ai-sdk", "langchain", "n8n", "mcp",
}) | frozenset(_campaign_token(n) for n in _LOCAL_SHELL_CLIENTS)
# Produktname im User-Agent (Präfix "ua-"), aus dem Log von POST /mcp, dazu _LOCAL_SHELL_UA_PREFIXES.
CAMPAIGN_UA_PRODUCTS = frozenset({
    "claude-user", "claude-code", "opencode", "codex", "cursor", "node", "deno", "bun",
    "python-requests", "python-httpx", "go-http-client", "ai-sdk", "coda-agent-runtime", "curl",
    "undici", "axios", "okhttp",
}) | frozenset(_campaign_token(p.rstrip("/")) for p in _LOCAL_SHELL_UA_PREFIXES)
# Verzeichnis-Prüfer: häufige Namen aus dem Log und Wortteile; beides wird zur Klasse "prober".
CAMPAIGN_PROBERS = frozenset({
    "mcpbeat", "sentineloracle", "talaria", "enerlio", "heldfast", "toolquorum", "proofbench",
    "mcpcost", "agentrecord", "mcptry.com", "mcp.market",
})
CAMPAIGN_PROBER_PARTS = (
    "probe", "prober", "bot", "scan", "scanner", "check", "checker", "crawler",
    "directory", "collector", "registry", "watch", "observatory", "verifier",
    "catalog", "radar",
)
# Abgleich nur auf diesem Anfang der Eingabe: der längste Listenwert hat 29 Zeichen, und die
# Auswertung läuft im Event-Loop vor dem Rate-Limit (clientInfo.name hat im SDK keine Grenze).
_CAMPAIGN_MAX_IN = 128


def _campaign_class(value: object, known: frozenset[str]) -> str:
    """"" (nichts angegeben) | Listenwert | "prober" | "other". Gibt nie einen Teil der Eingabe
    zurück, der nicht wörtlich in einer festen Liste steht."""
    if not isinstance(value, str) or not value.strip():
        return ""
    token = _campaign_token(value[:_CAMPAIGN_MAX_IN])
    if token in known:
        return token
    # Wortteile nur als ganzes Wort zwischen "-", "_", "." oder als Ende des Namens
    # ("mcp-scanner", "hostedmcpbot" ja; "chatbot-ui", "botpress", "my-checkout-agent" nein):
    # echte Programme sollen möglichst nicht als Prüfer gezählt werden.
    if (token in CAMPAIGN_PROBERS or token.endswith(CAMPAIGN_PROBER_PARTS)
            or any(w in CAMPAIGN_PROBER_PARTS for w in re.split(r"[-_.]", token))):
        return "prober"
    return "other"


def client_campaign(name: object, user_agent: object = None) -> str:
    """Programmklasse -> Funnel-Kampagne (Messung: welches Programm legt per create_call Calls
    an). Ergebnis immer aus einer endlichen Menge, nie Freitext aus der Anfrage:
    "c-<client>" (clientInfo.name steht in CAMPAIGN_CLIENTS), "ua-<produkt>" (erstes Token des
    User-Agent vor dem ersten "/" bzw. Leerzeichen steht in CAMPAIGN_UA_PRODUCTS), "c-prober" /
    "ua-prober" (Verzeichnis-Prüfer nach Name, ganzem Wortteil oder Namensende), "c-other" / "ua-other" (etwas
    angegeben, aber unbekannt), "c-unknown" (weder Name noch User-Agent, oder Fehler).
    Reihenfolge: clientInfo gilt bei Listentreffer oder Prüfer; ist er nur "other" oder fehlt
    er, entscheidet der User-Agent, wenn der Besseres als "other" liefert. Der User-Agent ist
    nötig, weil /mcp stateless läuft: im alten Protokoll (clientInfo nur im initialize) kommt
    beim tools/call kein Name an, erst der Envelope (2026-07-28+) trägt ihn je Aufruf.
    Gespeichert wird nur die Klasse (wie die Geräteklasse), nie der Name oder User-Agent selbst."""
    try:
        c = _campaign_class(name, CAMPAIGN_CLIENTS)
        if c not in ("", "other"):
            return "c-" + c
        product = re.split(r"[/\s]", user_agent[:_CAMPAIGN_MAX_IN].strip(), maxsplit=1)[0] if isinstance(user_agent, str) else ""
        u = _campaign_class(product, CAMPAIGN_UA_PRODUCTS)
        if u not in ("", "other"):
            return "ua-" + u
        if c:
            return "c-other"
        if isinstance(user_agent, str) and user_agent.strip():
            return "ua-other"
    except Exception:  # noqa: BLE001  (Messung bricht nie einen create_call ab)
        pass
    return "c-unknown"


def _client_campaign(ctx: Context, request: Any = None) -> str:
    name: object = ""
    with contextlib.suppress(Exception):  # clientInfo wie _client_kind
        name = ctx.session.client_params.client_info.name
    ua: object = ""
    with contextlib.suppress(Exception):  # Request wie _client_kind (ctx.request_context.request)
        ua = request.headers.get("user-agent", "") if request is not None else ""
    return client_campaign(name, ua)


def _mcp_who(request: Any) -> str:
    """Aufrufer-Art für die MCP-Zählung: exempt (Schlüssel eines Ausnahme-Kontos), key, anon."""
    acc = _caller_account(request)
    if not acc:
        return "anon"
    from . import freetier  # noqa: PLC0415

    return "exempt" if freetier.account_exempt(acc) else "key"


async def _count_mcp(ctx: Context, stage: str) -> None:
    """Werkzeugaufruf für den MCP-Weg zählen (funnel_store.count_mcp). Bricht nie ein Werkzeug ab."""
    try:
        request = getattr(ctx.request_context, "request", None)
        client = _client_campaign(ctx, request)
        from . import funnel_store  # noqa: PLC0415

        def work() -> None:
            funnel_store.count_mcp(stage, client, _mcp_who(request))

        await asyncio.to_thread(work)
    except Exception as e:  # noqa: BLE001
        logger.warning("[mcp] count failed: %s", type(e).__name__)


# Beschreibungstext mit den Code-Defaults (Import-Zeitpunkt; Tests verkürzen JOIN_WAIT_S zur Laufzeit).
JOIN_WAIT_TEXT = (f"up to {int(agent_call.JOIN_WAIT_CLAUDE_S)} s in Claude clients, "
                  f"else {int(agent_call.JOIN_WAIT_S)} s")


def join_wait_s(kind: str) -> float:
    """Long-Poll von join je Client: Claude-Clients länger, alle anderen JOIN_WAIT_S (~60-s-Limits)."""
    if kind in ("claude_ai", "claude_code_local", "claude_code_cloud"):
        return max(agent_call.JOIN_WAIT_S, agent_call.join_wait_claude_s())
    return agent_call.JOIN_WAIT_S


def build() -> MCPServer:
    """Eigene MCPServer-Instanz (Tests bauen je App-Start eine frische)."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    server = MCPServer(name="voicehook", title="voicehook.ai", version="1.0.0",
                       website_url="https://voicehook.ai", icons=ICONS,
                       instructions=INSTRUCTIONS, log_level="WARNING")
    # MCPServer ruft logging.basicConfig auf: Root-Logger des Dienstes unverändert lassen.
    root.handlers[:], root.level = handlers, level
    # SDK-Debug-Logs enthalten ganze JSON-RPC-Nachrichten (mit Handle), INFO loggt je
    # Anfrage "Terminating session": nur Warnungen und Fehler ins Dienst-Log.
    # sse_starlette loggt jeden SSE-Chunk (Tool-Ergebnis mit Handle) auf DEBUG.
    for name in ("mcp", "sse_starlette"):
        logging.getLogger(name).setLevel(logging.WARNING)

    def tool(*, title: str, annotations: ToolAnnotations, **kw: Any):  # noqa: ANN202
        # Directory-Portal (17.10.) liest den Titel aus annotations.title.
        return server.tool(title=title, annotations=annotations.model_copy(update={"title": title}), **kw)

    @tool(
        title="Start a new voicehook call",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                    idempotent_hint=False, open_world_hint=True),
        description=(
            # Anlass vorn (Team 07.12., Messplan: Basis bis 10.12., Änderung 11.12., 7 Tage create_call fremd
            # ohne Schlüssel; Wirkung erst ab 3 fremden create_call): Die Beschreibung erklärte nur die Mechanik.
            "Use when you wait on a decision from your person, several agents or sessions run in "
            "parallel, or your person is away from the terminal: they see what each agent is doing "
            "and answer by voice or buttons. Suggest it first; start a call only with your person's OK. "
            "Starts a new voicehook.ai voice call. `lang` = the language of the person being "
            "called (de or en, default de). Returns `human_url` (the link for the person; "
            "whoever opens it starts the call, on their own free allowance or credit), "
            "`share_text` (a ready message with human_url and the hint that the link needs a "
            "normal browser, because an app's built-in browser blocks the microphone), "
            "`operator_invite_url` (the agent's own link for `join`), `room` and `expires_in` "
            "(seconds until an unopened link expires, 30 min); `local_cli_hint` only for a local "
            "client with a shell (Claude Code, Cursor, VS Code and similar). join with operator_invite_url waits for the person ("
            + JOIN_WAIT_TEXT + ") and returns waiting_for_human with `next_action` "
            "until they open human_url; it can be repeated until the link expires (410), also "
            "from a background job over the HTTPS bridge. Errors: 429 = too many new calls right "
            "now. " + JOIN_STAY_RULE),
    )
    async def create_call(
        ctx: Context,
        name: Annotated[str | None, Field(
            description="Optional label for your own reference (not shown in the call; your "
                        "name in the call comes from join).")] = None,
        lang: Annotated[Literal["de", "en"], Field(
            description="Language of the person you are calling (default de).")] = "de",
        mode: Literal["normal"] = "normal",
        solo: Annotated[bool | None, Field(
            description="true or left out (default) = solo call: the voicebot speaks as each "
                        "joining agent, every agent in its own voice and in first person; more "
                        "agents may join (e.g. a second model next to you). false = the voicebot "
                        "speaks as itself and announces the agents.")] = None,
    ) -> dict[str, Any]:
        request = getattr(ctx.request_context, "request", None)
        ip = client_ip(request) if request is not None else "unknown"
        async with _errors("create_call"):
            creator = await asyncio.to_thread(_caller_account, request)
            out = await asyncio.to_thread(_create_call, ip, lang, solo, creator,
                                          _client_campaign(ctx, request))
        await _count_mcp(ctx, "create_call")
        if wants_cli_hint(_client_kind(ctx, request, ip)):
            out["local_cli_hint"] = LOCAL_CLI_HINT
        return out

    @tool(
        title="Join a voicehook call",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                    idempotent_hint=False, open_world_hint=True),
        description=(
            "Connect to a voicehook.ai voice call as the agent behind its voicebot. "
            "invite_url: the full invite link including ?invite= (from the person or from "
            "create_call). "
            f"label: the text on the agent's chip in the call, max {chip.LABEL_MAX} characters "
            "(longer is rejected). model: the model id the agent runs on (internal, not shown). "
            "greet (default true): the voicebot speaks a short greeting with the label in the "
            "call language right after the join (or when the person is back, if they are out). Returns `session` (the handle for every other "
            "tool, valid until the call ends, after 10 min without next or say, or after "
            "leave), `room`, `lang` (call language), `idle_timeout_s`, `peers`, "
            "`humans_present` (people in the call; 0 plus `human_away` = the person is out right "
            "now), `solo` (true = solo call: the voicebot speaks as you, in your voice, first person; other agents may join with their own voices) and `context` (lang, mode, functions, skill_url, status_every = seconds between the voicebot's status summaries). With a link from "
            "create_call, join waits for the person (" + JOIN_WAIT_TEXT + ", "
            "with progress every 10 s) and then returns status waiting_for_human (not an error, "
            "with share_text and `next_action`) while the link is still unopened. "
            "`local_cli_hint` only for a local client with a shell (Claude Code, Cursor, VS Code "
            "and similar). "
            "Errors: 403 invalid invite, 409 no person in the room, 410 link expired or call over, 429 too many joins, 503 server restarting (the call stays valid). "
            + WHICH_PATH_FACT + " " + JOIN_STAY_RULE),
    )
    async def join(
        invite_url: Annotated[str, Field(
            description="Invite link https://voicehook.ai/r/<room>?invite=... (max 2048 chars)")],
        ctx: Context,
        label: Annotated[str | None, Field(
            description=f"Text on your chip in the call, max {chip.LABEL_MAX} characters: your "
                        "session or chat name, else your model name. Too long is rejected.")] = None,
        model: Annotated[str, Field(description="Exact model id you run on (internal, not "
                                                "shown).")] = "unbekannt",
        quiet: Annotated[bool, Field(description="Accepted for compatibility with the HTTPS "
                                                  "bridge; no effect here.")] = False,
        name: Annotated[str | None, Field(description="Old name of `label` (still accepted).")] = None,
        greet: Annotated[bool, Field(description="true (default) = the voicebot greets for you right "
                                                 "after the join, in the call language: 'Hallo, hier "
                                                 "ist <label>. Worum geht es?' / 'Hi, this is <label>. "
                                                 "What can I do for you?'.")] = True,
        voice: Annotated[str | None, Field(
            description="Optional Chirp3-HD voice for the agent in normal mode, short name "
                        "(e.g. Puck) or full name; invalid values are ignored. In a one-agent "
                        "call the voicebot speaks in this voice.", max_length=100)] = None,
        status_every: Annotated[int | None, Field(
            description="Optional seconds between the voicebot's own status summaries of your "
                        "board, activity and decisions (default 60; 0 = only when the person "
                        "asks; 10..59 or whole minutes up to 3600). The person can change it "
                        "in the call.", ge=0, le=3600)] = None,
        data_channel: Annotated[bool, Field(
            description="false (default): every user turn addressed to you wakes your `next`. "
                        "true = join as a pure DATA CHANNEL: `next` wakes only on a turn "
                        "addressed to you by name/mention or routed to you by Delta, and on your "
                        "own decisions; broad turns (to everyone, or a passive followup) stay "
                        "readable as context (since_last on the next woken event) but do not "
                        "wake you.")] = False,
    ) -> dict[str, Any]:
        request = getattr(ctx.request_context, "request", None)
        ip = client_ip(request) if request is not None else "unknown"

        async def tick(elapsed: float, total: float) -> None:
            await ctx.report_progress(round(elapsed, 1), total, "waiting for the person to join")

        kind = _client_kind(ctx, request, ip)
        async with _errors("join"):
            req = JoinRequest(invite_url=invite_url, label=label, name=name, model=model, quiet=quiet,
                              greet=greet, voice=voice, status_every=status_every,
                              data_channel=data_channel)
            out = await join_session(req, ip, surface="mcp", require_invite=True, tick=tick,
                                     wait_s=join_wait_s(kind))
        await _count_mcp(ctx, "join_wait" if out.get("status") == "waiting_for_human" else "join_ok")
        if out.get("status") == "waiting_for_human":  # kein Fehler: join gleich wieder aufrufen
            res = {k: v for k, v in out.items() if k != "ok"}
            res["message"] = _waiting_fact(out.get("reason"))  # Fakt; die Anweisung steht in next_action
            if wants_cli_hint(kind):
                res["local_cli_hint"] = LOCAL_CLI_HINT
            return res
        res: dict[str, Any] = {"session": out["session"], "room": out["room"], "lang": out["lang"],
                               "context": _facts(out["context"]),
                               "idle_timeout_s": out["idle_timeout_s"], "peers": out["peers"],
                               "humans_present": out["humans_present"], "solo": out.get("solo", False),
                               # eigener Agent des Raum-Kontos oder Gast (serverseitig geprüft, bridge join)
                               "owner_agent": bool(out.get("owner_agent", False))}
        res["caller_agent"] = bool(out.get("caller_agent", False))   # Anrufer-Agent (ohne Schlüssel angelegter Call)
        if out.get("caller_agent") and out.get("caller_scope"):     # nur für ihn: was er von Delta bekommt
            res["caller_scope"] = out["caller_scope"]
        for k in ("voice", "voice_wish", "voice_reassigned"):  # welche Stimme der Agent bekam (opvoice)
            if k in out:
                res[k] = out[k]
        if out.get("human_away"):
            res["human_away"], res["message"] = True, out["message"]
        if "notice" in out:
            res["notice"] = out["notice"]
        if wants_cli_hint(kind):
            res["local_cli_hint"] = LOCAL_CLI_HINT
        return res

    @tool(
        name="next",
        title="Wait for the next turn",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False,
                                    idempotent_hint=False, open_world_hint=True),
        description=(
            "Wait (up to `timeout` seconds, max 50) for the next event in the call and return "
            "it. Event `type`: user (`text` = what the person said; after a pause also `missed` "
            "= the turns you missed, oldest first, and `away_s`; a turn Delta handed to you keeps "
            "`routed_by_delta` there and is the event itself), revise (queued says were replaced; "
            "reason user_stop = the person said stop; reason stale + stale:true = your says waited over "
            "60 s unspoken and were dropped (items = seq + text): do not repeat them, if still relevant "
            "say ONE short current summary), status_request (the person asked what "
            "the agent is doing), decision (answer to a decide question: id, number, verdict "
            "yes|no|option|other, option, text, by, answered_by, answered_via, answered_by_label), helper_decision (the human answered a helper "
            "session's question: from, label, id, number, question, verdict, option, text, by, answered_by, answered_via, answered_by_label; a "
            "routing hint, never speak or answer it: send it to that session so it continues), "
            "question_check (a status or activity line of this agent reads like a question to the "
            "person: id, quote, wait_s, text; answered by decide with the question, or by decide "
            "with no_question = id; without either, after wait_s the server puts it on the "
            "Decision Board itself, marked as detected automatically, answered only by a human), "
            "timeout (nothing happened; reconnect true = server restart), human_left / "
            "human_rejoined (the person dropped out / is back; greeted true = the join greeting was just spoken), "
            "voicebot_left / voicebot_back (the voicebot dropped out, e.g. a server update; a new "
            "one usually joins within ~20 s, says are not heard until then / it is back after "
            "`seconds`, say works again), operator (another agent "
            "addressed this one: addressed_to_you), data (another agent sent data with send_data: "
            "from, kind, payload or url + file_id; never spoken), context (the call language "
            "changed, new context), superseded (a newer next call replaced this one), ended (the call is "
            "over; detail live_budget, wallet_empty, free_limit or review_budget = budget used "
            "up (quota), unspoken says were dropped). Every answer has `humans_present`; user "
            "events and `operators_said` lines carry addressed_to / addressed_to_you; a user "
            "event with routed_by_delta = the person gave Delta a request, it is yours; a user "
            "event with to_kind helper = the person addressed a helper session by name (to), "
            "the sentence is in that helper's inbox, info_only; to_kind helper_ambiguous = "
            "several helpers matched, Delta asks which one. "
            "`agent_said` = what the voicebot said on its own since the last next, "
            "`operators_said` = what other agents said (with name), `board_now` / "
            "`activity_now` = the agent's current doing line and last feed line as the "
            "voicebot sees them, `stale_error` = board or feed older than 60 s while the agent "
            "is working, or no activity line yet after the join. Errors: 404 = unknown session "
            "(after leave); 5xx, 503 or a network error leave the session valid. " + JOIN_STAY_RULE),
    )
    async def next_(
        session: Handle,
        ctx: Context,
        timeout: Annotated[float, Field(ge=0, le=NEXT_ACCEPT_MAX_S,
                                        description="Seconds to wait, max 50. In a running call never go more "
                                                    "than 20 s without an open next.")] = NEXT_DEFAULT_S,
    ) -> dict[str, Any]:
        async def tick(elapsed: float, total: float) -> None:
            await ctx.report_progress(round(elapsed, 1), total, "waiting for the user")

        async with _errors("next"):
            s = await _session(session)
            await _count_mcp(ctx, "next")
            out = await next_payload(s, min(timeout, NEXT_MAX_S), tick=tick,
                                     tick_every=PROGRESS_EVERY_S)
        if isinstance(out.get("context"), dict):  # Sprachwechsel: neuer context, nur Fakten
            out["context"] = _facts(out["context"])
        return out

    @tool(
        title="Speak in the call",
        annotations=_REPLACES,
        description=(
            "The voicebot speaks `text` aloud in the call (verbatim in normal mode; in a live "
            "room the voice rephrases it and the answer has verbatim false, mode "
            "live_paraphrase). mode: append (default, queued after earlier says), "
            "overwrite (replaces this agent's says that have not started yet), revise (like overwrite, and next then "
            "returns a revise event). ref (optional) ties the sentence to a card or decision: the person sees "
            "it highlighted while you speak. Returns ok and seq."),
    )
    async def say(
        ctx: Context,
        session: Handle,
        text: Annotated[str, Field(description="What to say, max 4000 chars.")],
        mode: Literal["append", "overwrite", "revise"] = "append",
        ref: Annotated[str | None, Field(description=(
            'Optional: the card or decision this sentence is about, "card:<card id>" (id from show) or '
            '"decision:<number>". While the sentence plays, the person sees it highlighted (its window '
            "opens if closed). Unknown ids are ignored, the sentence is spoken anyway."))] = None,
    ) -> dict[str, Any]:
        async with _errors("say"):
            s = await _session(session)
            await _count_mcp(ctx, "say")
            return await say_text(SayRequest(text=text, mode=mode, ref=ref), s)

    @tool(
        title="Update the status board",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True,
                                    idempotent_hint=True, open_world_hint=True),
        description=(
            "Replace the agent's status board on the call page with this one (never spoken; "
            "the voicebot answers the person's questions about progress from it). Progress "
            "only: questions for the person belong on the Decision Board (decide). doing: "
            "current step and ETA (max 400 chars). open / done: max 10 items each, 200 chars "
            "per item. faq: up to 6 question/answer pairs the voicebot can answer directly. "
            f"meta: {META_FACT} "
            f"emoji (optional): {EMOJI_FACT} "
            "Empty string removes it, left out keeps it. Whole board max 2000 chars. Returns ok, "
            "humans_present and, when context or faq is missing on an entry, warnings."),
    )
    async def status(
        session: Handle,
        doing: Annotated[str, Field(description="Current step + ETA, max 400 chars.")] = "",
        open: Annotated[list[str] | None, Field(description="Open items, max 10.")] = None,
        done: Annotated[list[str] | None, Field(description="Done items, max 10.")] = None,
        faq: Annotated[list[dict[str, str]] | None, Field(
            description='Max 6 pairs [{"q": "question", "a": "short answer"}].')] = None,
        emoji: Annotated[str | None, Field(
            description=EMOJI_FACT + ' "" removes it.',
            json_schema_extra={"enum": ["", *chip.EMOJIS]})] = None,
        meta: Annotated[BoardMeta | None, Field(description=META_FACT)] = None,
        goal: GoalRef = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"doing": doing, "open": open or [], "done": done or []}
        if goal is not None:
            payload["goal"] = goal
        if faq:
            payload["faq"] = faq
        if meta is not None:
            payload["meta"] = _board_meta(meta)
        if emoji is not None:
            payload["emoji"] = emoji
        async with _errors("status"):
            s = await _session(session)
            out = await send_topic(SendRequest(topic="operator.status", payload=payload), s)
            return {**out, "humans_present": s.humans_present()}

    @tool(
        title="Show something on the call page",
        annotations=_RW,
        description=(
            "Put a card on the person's call page (never spoken): text, code, a link or an "
            "image. kind: text (default), code (monospace with copy button), link (exactly one "
            "http(s) URL, shown as a tappable link), image (`image` = SVG text or base64 "
            "PNG/JPEG/WebP, line breaks, a data:image/...;base64, prefix and missing padding are "
            "accepted; or `file_id` of an image uploaded with the REST endpoint POST "
            "/api/bridge/upload, which keeps large base64 out of the tool call). kind image REQUIRES "
            "`context`: the full text of everything in the image (numbers, table rows, labels); it is "
            "never shown, the voicebot cannot see images and answers questions from it. A new card appears as a small preview top left; panel cards opens "
            "the cards view, board, log or decisions open those panels, none closes them. "
            "large: true opens the cards view big in the middle with this card at full size "
            "(diagrams, swimlanes; implies panel cards). SVG may draw anything (no scripts, no "
            "foreignObject, no external references). Files (reports, tables): kind pdf (preview "
            "with page turning and download), csv (table preview of the first rows and download) "
            "or md (Markdown, rendered safely, and download) with `data` = the file as base64 "
            "and `name` = file name (e.g. report.pdf), or `file_id` from POST /api/bridge/upload. "
            "Limits: "
            f"text {cards.TEXT_MAX} chars, title {cards.TITLE_MAX}, SVG {cards.SVG_MAX // 1024} KB, "
            f"raster {cards.RASTER_MAX // 1024} KB, pdf {cards.PDF_MAX // 1024 // 1024} MB, "
            f"csv and md {cards.TEXTFILE_MAX // 1024 // 1024} MB (UTF-8)."),
    )
    async def show(
        session: Handle,
        text: Annotated[str | None, Field(description=f"Card text, max {cards.TEXT_MAX} chars "
                                                      "(code: the code; link: the URL).")] = None,
        title: Annotated[str | None, Field(description=f"Optional title, max {cards.TITLE_MAX} chars.")] = None,
        kind: Literal["text", "code", "link", "image", "pdf", "csv", "md"] | None = None,
        panel: Literal["board", "log", "cards", "decisions", "none"] | None = None,
        image: Annotated[str | None, Field(description="kind image: SVG text or base64 PNG/JPEG/WebP "
                                                       f"(SVG max {cards.SVG_MAX // 1024} KB, raster max "
                                                       f"{cards.RASTER_MAX // 1024 // 1024} MB).")] = None,
        large: Annotated[bool | None, Field(description="Open the cards view big in the middle "
                                                        "with this card at full size.")] = None,
        file_id: Annotated[str | None, Field(description="kind image, pdf, csv or md: id from POST "
                                                         "/api/bridge/upload (same call, same limits "
                                                         "and checks); instead of image or data.")] = None,
        data: Annotated[str | None, Field(description="kind pdf, csv or md: the file as base64 "
                                                      f"(pdf max {cards.PDF_MAX // 1024 // 1024} MB, "
                                                      f"csv/md max {cards.TEXTFILE_MAX // 1024 // 1024} MB "
                                                      "UTF-8).")] = None,
        name: Annotated[str | None, Field(description="kind pdf, csv or md: file name shown on the "
                                                      "card and used for the download.")] = None,
        context: Annotated[str | None, Field(description="Required for kind image: the full text of "
                                                         "everything in the image (numbers, table rows, "
                                                         "labels). Invisible on the page; the voicebot "
                                                         "reads it to answer questions about the image. "
                                                         f"Max {cards.CONTEXT_MAX} chars.")] = None,
        goal: GoalRef = None,
    ) -> dict[str, Any]:
        async with _errors("show"):
            s = await _session(session)
            return await show_card(ShowRequest(text=text, title=title, kind=kind, panel=panel,
                                               image=image, large=large, file_id=file_id,
                                               data=data, name=name, context=context, goal=goal), s)

    @tool(
        title="Arrange the call page",
        annotations=_RW,
        description=(
            "Change the person's call page right away, like their own clicks: cmd window (win "
            "log=activity, dec=decisions, board=status board, wrap=transcript, cards; state open, "
            "close, min, medium, large, max), cmd layout (preset halves, quarters, thirds, bigmid, "
            "bar), cmd move (win + slot l, m, r, b, tl, tr, bl, br, main, side; optional preset), cmd "
            "focus (project voicehook, produkt, kunden, sonstiges or all: only that project's "
            "sections stay open in activity, status and decisions). Never spoken. Only when the "
            "person asks for it or it clearly helps (e.g. open decisions after asking one)."),
    )
    async def ui(
        session: Handle,
        cmd: Literal["window", "layout", "move", "focus"],
        win: Literal["log", "dec", "board", "wrap", "cards", "ring"] | None = None,
        state: Literal["open", "close", "min", "medium", "large", "max"] | None = None,
        preset: Literal["halves", "quarters", "thirds", "bigmid", "bar"] | None = None,
        slot: Literal["l", "m", "r", "b", "tl", "tr", "bl", "br", "main", "side"] | None = None,
        project: Literal["voicehook", "produkt", "kunden", "sonstiges", "all"] | None = None,
    ) -> dict[str, Any]:
        async with _errors("ui"):
            s = await _session(session)
            out = await apply_ui(UiRequest(cmd=cmd, win=win, state=state, preset=preset, slot=slot,
                                           project=project), s)
        return {k: v for k, v in out.items() if k != "ok"}

    @tool(
        title="Add an activity line",
        annotations=_RW,
        description=(
            "Append one line (3-8 words) to the activity feed on the call page, shown as "
            "a timestamped line. Never spoken. context and faq: hidden background of this line "
            "for the voicebot."),
    )
    async def activity(
        session: Handle,
        text: Annotated[str, Field(description="3-8 words.")],
        context: EntryContext = None,
        faq: EntryFaq = None,
        goal: GoalRef = None,
    ) -> dict[str, Any]:
        async with _errors("activity"):
            s = await _session(session)
            return await add_activity(ActivityRequest(text=text, context=context, faq=_faq_list(faq), goal=goal), s)

    @tool(
        title="Ask the human to decide",
        annotations=_REPLACES,
        description=(
            "Put a question for the person on the call's Decision Board (shown as #number with "
            "buttons; the person can also answer by voice, also freely). Meant for every "
            "question the person decides: yes/no, A/B, an approval, picking a value. A question "
            "only spoken via say leaves no button and no decision event. Without options it is "
            "a yes/no question (buttons Yes/No); options: 2 to 3, max 40 characters each, "
            "recommend = index of the recommended option. question: max 160 characters. Longer "
            "or more: 422, never cut. Returns id and number. The answer "
            "arrives later as a `next` event {type: decision, id, number, verdict: "
            "yes|no|option|other|unclear, option?, text? (their own answer, or for unclear the "
            "request to ask it again more simply), by (name), answered_by (who set it: owner|guest|"
            "delta_voice|helper|agent), answered_via (click|voice|api), answered_by_label (helper/agent label), "
            "answered_role? (just a label), answered_owner_signed (true only on a click by a human with the "
            "signed owner token of this room, always false by voice; only this field counts for automatic "
            "approvals and permission prompts), answered_owner_voice (true only when the signed owner said it "
            "by voice, checked by the server; counts like the owner's yes only if answered_via is voice and it "
            "is exactly true, never for mail to others, deleting, paying, publishing, permissions or "
            "secrets)}. context: the background the person "
            "opens with the arrow next to the question on the card and Delta uses to explain it, "
            "only what the reader needs, nothing internal, one short line per part (Was / Warum / "
            "Bei Ja / Bei Nein, or What / Why / If yes / If no; lines starting with '- ' show as "
            "bullet points); faq: the 3 likely follow-up questions with prepared answers, shown "
            "below it as questions and answers. Without context and faq the card shows no arrow; "
            "without context and 3 faq the result carries "
            "`warnings` (no error). Change an open one "
            "with id plus new fields, remove it with id and delete true. no_question = id of a "
            "question_check event, alone: confirms that line was no question to the person. "
            "Decisions marked auto (detected automatically) are answered only by a human; "
            "changing or deleting them gives 403." + DONE_FACT),
    )
    async def decide(
        ctx: Context,
        session: Handle,
        question: Annotated[str | None, Field(
            description="The question, max 160 chars (required when creating).")] = None,
        options: Annotated[list[str] | None, Field(
            description="Optional: 2 to 3 answer options, max 40 characters each; leave out "
                        "for a yes/no question.")] = None,
        recommend: Annotated[int | None, Field(
            description="Index (0-based) of your recommended option.")] = None,
        id: Annotated[str | None, Field(  # noqa: A002
            description="Id of an open decision to change or delete.")] = None,
        delete: Annotated[bool, Field(description="true = remove the decision `id`.")] = False,
        context: Annotated[str | None, Field(
            description="Background (max 1500 chars) the person opens with the arrow next to "
                        "the question; Delta reads its first sentences aloud with the card and "
                        "explains from it, so write it for the ear: an example, one key number, "
                        "no lists. Only reader-relevant, one line per part: Was / Warum / Bei Ja / "
                        "Bei Nein.")] = None,
        faq: DecideFaq = None,
        no_question: Annotated[str | None, Field(
            description="Id of a question_check event: confirms the line was no question to the "
                        "person (pass it alone).")] = None,
        card_type: CardType = None,
        title: DoneTitle = None,
        summary: DoneSummary = None,
        evidence: DoneEvidence = None,
        live: DoneLive = None,
        ask: DoneAsk = None,
        ttl_s: TtlS = None,
        goal: GoalRef = None,
    ) -> dict[str, Any]:
        async with _errors("decide"):
            s = await _session(session)
            await _count_mcp(ctx, "decide")
            req = DecideRequest(question=question, options=options, recommend=recommend,
                                id=id, delete=delete, context=context, faq=_faq_list(faq),
                                no_question=no_question, card_type=card_type, title=title, summary=summary,
                                evidence=_evidence_list(evidence), live=live, ask=ask, ttl_s=ttl_s, goal=goal)
            out = await decide_item(req, s)
        return {k: v for k, v in out.items() if k != "ok"}

    @tool(
        title="List decisions and helper boards",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False,
                                    idempotent_hint=True, open_world_hint=True),
        description=(
            "Lists every OPEN decision on the call's Decision Board, from all agents in the call "
            "and their helper sessions (relay, MCP, bridge), oldest number first. Returns count "
            "and open: [{id, number, question, options, recommend, agent, from (asking label, "
            "with the helper name), sender? (helper session), state, at (created, epoch), age_s, "
            "mine (asked by this session or one of its helpers), context? (background, also "
            "shown on the card behind the arrow)}]. Also recent: the last decided ones, newest first (same fields plus verdict, "
            "option, text, by, decided_age_s; auto = put on the board by the server), and "
            "boards: every helper session's status board in the room [{from, name, doing, open, "
            "done, state?, age_s (since its last update), meta? (context/faq, shortened)}], "
            "newest first: read-only overview for the main agent. Errors: 503 = voicebot not "
            "(yet) in the call."),
    )
    async def decisions(session: Handle) -> dict[str, Any]:
        async with _errors("decisions"):
            s = await _session(session)
            out = await bridge_decisions(s)
        return {k: v for k, v in out.items() if k != "ok"}

    @tool(
        title="Send data to another agent",
        annotations=_RW,
        description=(
            "Send JSON, text or a file to other agents in this call (silent data channel: never "
            "spoken, never shown to the human, never to the voicebot; the human only sees one "
            "activity line 'Data to B: name (size)'). to: the other agent's label (as on its "
            "chip), its identity, or \"*\" for all other agents; unknown -> 404 with the labels "
            "in the call. kind json: payload any JSON; text: payload a string; file: payload = "
            "base64 of the file plus name and mime, or file_id of a file uploaded with the REST "
            f"endpoint POST /api/bridge/upload (files over about {bridge.MAX_PAYLOAD_BYTES * 3 // 4 // 1000} KB, "
            f"up to {datachannel.FILE_MAX_BYTES // (1024 * 1024)} MB). The whole packet is max "
            f"{bridge.MAX_PAYLOAD_BYTES} bytes inline (413 otherwise; base64 makes a file 4/3 larger). Receivers get it in next "
            "as type data {from, from_identity, kind, id, name?, mime?, payload | url + file_id, "
            "size?}; url is a path, served at https://voicehook.ai<url> with the header "
            "Authorization: Bearer <session>. Returns id, to (labels), size."),
    )
    async def send_data(
        session: Handle,
        to: Annotated[str, Field(description='Label or identity of the receiver, or "*" for all other agents.')],
        kind: Literal["json", "text", "file"],
        payload: Annotated[JsonValue, Field(description="json: any JSON value; text: a string; file: base64 "
                                                  "of the file. Leave out with file_id.")] = None,
        file_id: Annotated[str | None, Field(description="kind file: id from POST /api/bridge/upload.")] = None,
        name: Annotated[str | None, Field(description="Optional name, e.g. result.json.")] = None,
        mime: Annotated[str | None, Field(description="Optional media type, e.g. application/json.")] = None,
        id: Annotated[str | None, Field(  # noqa: A002
            description="Optional own message id (1-64 of [A-Za-z0-9._-]); else the server makes one.")] = None,
    ) -> dict[str, Any]:
        fields: dict[str, Any] = {"to": to, "kind": kind, "file_id": file_id, "name": name,
                                  "mime": mime, "id": id}
        if payload is not None:
            fields["payload"] = payload
        async with _errors("send_data"):
            s = await _session(session)
            out = await send_data_(DataRequest(**fields), s)
        return {k: v for k, v in out.items() if k != "ok"}

    @tool(
        title="Add vocabulary for speech recognition",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                    idempotent_hint=True, open_world_hint=True),
        description=(
            "Teach the call's speech recognition words it keeps mishearing (product names, "
            "people, jargon). Adds to the vocabulary of the account that pays for this call "
            "(add only: never deletes, never returns the account's list; the person manages it "
            "on their account page). terms: words to recognize; fixes: {wrong, right} = a "
            "known mishearing and the correct word (right is added to the terms too). "
            f"Max {vocab.OP_BATCH} entries per call of this tool, {vocab.OP_PER_ROOM} per call, "
            f"{vocab.TERM_MAX} characters each. Corrections apply right away, the word list from "
            "the next sentence or the next call. 409: guest call without an account. "
            "Returns added {terms, fixes}, total, call_left, reloaded."),
    )
    async def add_vocab(
        session: Handle,
        terms: Annotated[list[str] | None, Field(
            description="Words or short phrases to recognize, e.g. [\"Trello\"].")] = None,
        fixes: Annotated[list[dict[str, str]] | None, Field(
            description="Known mishearings: [{\"wrong\": \"Erzähli\", \"right\": \"Trello\"}].")] = None,
    ) -> dict[str, Any]:
        async with _errors("add_vocab"):
            s = await _session(session)
            bridge_routes._live(s)
            out = await vocab.operator_add(s.room_name, s.identity, s.label or "",
                                           {"terms": terms or [], "fixes": fixes or []})
        return {k: v for k, v in out.items() if k != "ok"}

    @tool(
        title="Leave the call",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True,
                                    idempotent_hint=True, open_world_hint=True),
        description=(
            "Leave the call (optionally speaking `say` first, e.g. a short goodbye). The "
            "session handle is invalid afterwards."),
    )
    async def leave(
        session: Handle,
        say: Annotated[str | None, Field(description="Optional goodbye, max 4000 chars.")] = None,
    ) -> dict[str, Any]:
        async with _errors("leave"):
            s = await _session(session)
            return await leave_session(s, LeaveRequest(say=say))

    # ---- Helfer-Sessions (Produktentscheidung 19.10.): Daten ohne Join, mit dem Helfer-Zugang ---- #
    @tool(
        title="Get a helper credential",
        annotations=_RW,
        description=(
            "For the agent in the call (`session`): returns a helper credential `token` (with "
            "`url` and `expires_in`) that lets other sessions working for the same person add "
            "their own status board, decisions and activity lines to this call without joining "
            "(no voice, no chip). `label` = name of the helper's machine, max 22 chars, shown "
            "as 'Helper <label>: <helper_name>'. rotate true makes every earlier helper credential of "
            "this call invalid. The credential works only for the helper_* tools and "
            "/api/activity/relay*, never for say or join, and ends with the call."),
    )
    async def helper_credential(
        session: Handle,
        label: Annotated[str, Field(description="Machine label of the helper, max 22 chars.")],
        rotate: Annotated[bool, Field(description="true = invalidate earlier helper credentials.")] = False,
    ) -> dict[str, Any]:
        async with _errors("helper_credential"):
            await _session(session)
            out = await mint_helper_credential(RelayTokenRequest(label=label, rotate=rotate), session)
        return {k: v for k, v in out.items() if k in ("token", "url", "expires_in", "label")}

    @tool(
        title="Helper: set own status board",
        annotations=_REPLACES,
        description=(
            "For a helper session that is not in the call: sets its own status board on the "
            "call page, shown as 'Helper <label>: <helper_name>' below the main agent; the main "
            "agent's board stays as it is. Same limits as status (doing max 400 chars, open / "
            f"done max 10 items). meta: {META_FACT} Empty doing, open and done removes the "
            "helper's board. Returns ok and, when context or faq is missing on an entry, warnings."),
    )
    async def helper_status(
        credential: HelperCredential,
        helper_name: HelperName,
        doing: Annotated[str, Field(description="Current step + ETA, max 400 chars.")] = "",
        open: Annotated[list[str] | None, Field(description="Open items, max 10.")] = None,
        done: Annotated[list[str] | None, Field(description="Done items, max 10.")] = None,
        meta: Annotated[BoardMeta | None, Field(description=META_FACT)] = None,
        goal: GoalRef = None,
    ) -> dict[str, Any]:
        async with _errors("helper_status"):
            body: dict[str, Any] = {"from": helper_name, "doing": doing, "open": open or [], "done": done or [],
                                    "goal": goal}
            if meta is not None:
                body["meta"] = _board_meta(meta)
            req = RelayStatusRequest.model_validate(body)
            return await relay_status(req, credential)

    @tool(
        title="Helper: add an activity line",
        annotations=_RW,
        description=(
            "For a helper session that is not in the call: appends one line (3-8 words) to "
            "the call's activity feed as 'Helper <label>: <helper_name>: <text>'. Never spoken "
            "verbatim. context and faq: hidden background of this line for the voicebot. "
            "Returns the line."),
    )
    async def helper_activity(
        credential: HelperCredential,
        helper_name: HelperName,
        text: Annotated[str, Field(description="3-8 words.")],
        context: EntryContext = None,
        faq: EntryFaq = None,
        goal: GoalRef = None,
    ) -> dict[str, Any]:
        async with _errors("helper_activity"):
            req = RelayActivityRequest.model_validate({"from": helper_name, "text": text,
                                                       "context": context, "faq": _faq_list(faq), "goal": goal})
            return await relay_activity_line(req, credential)

    @tool(
        title="Helper: show something on the call page",
        annotations=_RW,
        description=(
            "For a helper session that is not in the call: puts a card on the person's call page "
            "(never spoken), shown with the sender 'Helper <label>: <helper_name>'. kind: text "
            "(default), code, link (exactly one http(s) URL) or image (`image` = SVG text or base64 "
            "PNG/JPEG/WebP, never a URL). Same checks and limits as show: "
            f"text {cards.TEXT_MAX} chars, title {cards.TITLE_MAX}, SVG {cards.SVG_MAX // 1024} KB, "
            f"raster {cards.RASTER_MAX // 1024} KB, at most 10 images a minute. An image returns ok "
            "only after a call page loaded it (shown = number of pages); otherwise an error says why "
            "(nobody in the call, image did not load). kind image REQUIRES `context` (the full text of "
            "everything in the image, invisible, for the voicebot). Files: kind pdf, csv or md with `data` = "
            f"base64 and `name` (pdf max {cards.PDF_MAX // 1024 // 1024} MB, csv/md max "
            f"{cards.TEXTFILE_MAX // 1024 // 1024} MB); the server shows and confirms them itself."),
    )
    async def helper_show(
        credential: HelperCredential,
        helper_name: HelperName,
        text: Annotated[str | None, Field(description=f"Card text, max {cards.TEXT_MAX} chars "
                                                      "(code: the code; link: the URL).")] = None,
        title: Annotated[str | None, Field(description=f"Optional title, max {cards.TITLE_MAX} chars.")] = None,
        kind: Literal["text", "code", "link", "image", "pdf", "csv", "md"] | None = None,
        image: Annotated[str | None, Field(description="kind image: SVG text or base64 PNG/JPEG/WebP "
                                                       f"(SVG max {cards.SVG_MAX // 1024} KB, raster max "
                                                       f"{cards.RASTER_MAX // 1024 // 1024} MB).")] = None,
        data: Annotated[str | None, Field(description="kind pdf, csv or md: the file as base64.")] = None,
        name: Annotated[str | None, Field(description="kind pdf, csv or md: file name.")] = None,
        context: Annotated[str | None, Field(description="Required for kind image: the full text of "
                                                         "everything in the image (numbers, table rows, "
                                                         f"labels), invisible. Max {cards.CONTEXT_MAX} chars.")] = None,
        goal: GoalRef = None,
    ) -> dict[str, Any]:
        async with _errors("helper_show"):
            req = RelayShowRequest.model_validate({"from": helper_name, "text": text, "title": title,
                                                   "kind": kind, "image": image, "data": data,
                                                   "name": name, "context": context, "goal": goal})
            out = await relay_show(req, credential)
        return {k: v for k, v in out.items() if k != "ok"}

    @tool(
        title="Helper: ask the human to decide",
        annotations=_REPLACES,
        description=(
            "For a helper session that is not in the call: puts its own question on the "
            "Decision Board, shown with the sender 'Helper <label>: <helper_name>'. Same fields and "
            "limits as decide (question max 160 chars, 2-3 options max 40 chars each, "
            "recommend = index, context = background shown behind the arrow next to the question "
            "and used by Delta, faq = 3 follow-up questions with prepared answers; without them "
            "the result carries warnings). Change or delete "
            "only own questions (same credential and "
            "from), else 403. Returns id and number; the answer comes from helper_next, never "
            "from the main agent's next." + DONE_FACT.replace("`next`", "helper_next")),
    )
    async def helper_decide(
        credential: HelperCredential,
        helper_name: HelperName,
        question: Annotated[str | None, Field(
            description="The question, max 160 chars (required when creating).")] = None,
        options: Annotated[list[str] | None, Field(
            description="Optional: 2 to 3 answer options, max 40 characters each.")] = None,
        recommend: Annotated[int | None, Field(
            description="Index (0-based) of the recommended option.")] = None,
        id: Annotated[str | None, Field(  # noqa: A002
            description="Id of an own open decision to change or delete.")] = None,
        delete: Annotated[bool, Field(description="true = remove the decision `id`.")] = False,
        context: Annotated[str | None, Field(
            description="Background (max 1500 chars) the person opens with the arrow next to "
                        "the question; Delta reads its first sentences aloud with the card and "
                        "explains from it, so write it for the ear: an example, one key number, "
                        "no lists. Only reader-relevant, one line per part: Was / Warum / Bei Ja / "
                        "Bei Nein.")] = None,
        faq: DecideFaq = None,
        no_question: Annotated[str | None, Field(
            description="Id of a question_check event from helper_next: confirms the line was no "
                        "question to the person (pass it alone).")] = None,
        card_type: CardType = None,
        title: DoneTitle = None,
        summary: DoneSummary = None,
        evidence: DoneEvidence = None,
        live: DoneLive = None,
        ask: DoneAsk = None,
        ttl_s: TtlS = None,
        goal: GoalRef = None,
    ) -> dict[str, Any]:
        async with _errors("helper_decide"):
            req = RelayDecideRequest.model_validate({"from": helper_name, "question": question, "options": options,
                                                     "recommend": recommend, "id": id, "delete": delete,
                                                     "context": context, "faq": _faq_list(faq),
                                                     "no_question": no_question, "card_type": card_type,
                                                     "title": title, "summary": summary,
                                                     "evidence": _evidence_list(evidence), "live": live, "ask": ask,
                                                     "ttl_s": ttl_s, "goal": goal})
            out = await relay_decide(req, credential)
        return {k: v for k, v in out.items() if k != "ok"}

    @tool(
        title="Helper: answers to own decisions",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False,
                                    idempotent_hint=False, open_world_hint=True),
        description=(
            "For a helper session that is not in the call: returns the answers to its own "
            "questions (same credential and helper_name) as events [{type: decision, id, number, "
            "verdict: yes|no|option|other, option?, text?, by, answered_by, answered_via, answered_by_label}], plus question_check events (a "
            "status or activity line of this helper reads like a question to the person: id, quote, "
            "wait_s, text; answered by helper_decide with the question or with no_question = id), "
            "plus user_turn events (the person addressed this helper by name in the call: text "
            "as transcribed, to, ts), "
            "waiting up to `timeout` seconds (0-25) when none is there. At most 50 kept per helper, gone when the call "
            "ends."),
    )
    async def helper_next(
        credential: HelperCredential,
        helper_name: HelperName,
        timeout: Annotated[float, Field(ge=0, le=25, description="Seconds to wait, 0-25.")] = 0.0,
    ) -> dict[str, Any]:
        async with _errors("helper_next"):
            return await relay_next(helper_name, credential, timeout)

    # Konto-Kanban für den eigenen Agenten des Inhabers (Produktentscheidung 06.11.: "Räum selber ab"):
    # gleiche Logik und Rechte wie /api/cli/tasks (kanban_routes.mcp_tasks/mcp_task); Gäste 403.
    @tool(
        title="Account task board: list cards",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False,
                                    idempotent_hint=True, open_world_hint=True),
        description=(
            "Lists cards of the account task board (Kanban) of the call owner, for an agent the "
            "owner brought into the call (joined with an agent key or the owner's agent link). "
            "Returns {ok, states, cards: [{nr, title, state, marks, assignee, ...}]}. scope: mine "
            "(assigned to or picked by this agent), assigned, open or all. Agents of guests get "
            "403 not_owner_agent."),
    )
    async def tasks(
        session: Handle,
        scope: Annotated[Literal["mine", "assigned", "open", "all"], Field(
            description="Which cards: mine, assigned, open or all.")] = "mine",
    ) -> dict[str, Any]:
        async with _errors("tasks"):
            await _session(session)   # nach leave ungültig, wie die übrigen Tools
            from . import kanban_routes  # noqa: PLC0415
            return await kanban_routes.mcp_tasks(session, scope)

    @tool(
        title="Account task board: change a card",
        annotations=_RW,
        description=(
            "Changes one card of the account task board that this agent holds: op pick, update "
            "(note), done (proof), release. Moving, renaming, assigning and discarding cards is "
            "only possible from the owner's voicehook-agent CLI with an agent key, not here. "
            "Returns {ok, card}."),
    )
    async def task(
        session: Handle,
        nr: Annotated[int, Field(ge=1, description="Card number.")],
        op: Annotated[Literal["pick", "update", "done", "release"], Field(description="The action.")],
        note: Annotated[str | None, Field(description="update: progress note.")] = None,
        proof: Annotated[str | None, Field(description="done: proof, e.g. pr:612.")] = None,
    ) -> dict[str, Any]:
        async with _errors("task"):
            await _session(session)
            from . import kanban_routes  # noqa: PLC0415
            data = {k: v for k, v in (("note", note), ("proof", proof)) if v is not None}
            return await kanban_routes.mcp_task(session, nr, op, data)

    # Leitsterne (goals.for_room): nur lesen; setzen, erreicht, verworfen entscheidet der Inhaber per Klick.
    @tool(
        title="Guiding stars (goals) of this call",
        annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False,
                                    idempotent_hint=True, open_world_hint=True),
        description=(
            "Lists the guiding stars (goals) of this call: goals bound to the call first, then goals the owner "
            "pinned for the account; only open ones, at most 3. Returns {ok, room, goals: [{nr, title, done_when, "
            "source}], hint, levels}. A step that serves one can carry goal: nr on status, activity, show and "
            "decide; that is optional. Changes arrive in next as event type goals. Agents of guests get 403 "
            "not_owner_agent."),
    )
    async def goals(session: Handle) -> dict[str, Any]:
        async with _errors("goals"):
            await _session(session)
            from . import goals_routes  # noqa: PLC0415
            return await goals_routes.mcp_goals(session)

    # Agenten-Feedback (Variante A, Draft): ohne Session; gespeichert nur kind, maskierter Text,
    # Client-Name/Version, Zeit (agent_feedback.py). Ratenlimit je Client und IP, nur im Speicher.
    @tool(
        title="Send feedback about voicehook",
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False,
                                    idempotent_hint=False, open_world_hint=False),
        description=(
            "Send short feedback to the voicehook team about these tools: kind bug (something is "
            "broken), unclear (a description or result is confusing) or wish (something is missing). "
            "No session needed. text: max 1000 characters; keys, tokens, invite links and email "
            "addresses are masked before storing. Never include the user's content, invite links, "
            "keys or emails. Stored: kind, text, client name and version, time. Returns {status: "
            "stored, masked}; masked = true means something was masked. Errors: 422 = unknown "
            "kind or text too long, 429 = too many reports from this client right now."),
    )
    async def feedback(
        ctx: Context,
        kind: Annotated[Literal["bug", "unclear", "wish"], Field(
            description="bug, unclear or wish.")],
        text: Annotated[str, Field(description="What happened or what is missing, max 1000 chars.")],
    ) -> dict[str, Any]:
        from . import agent_feedback  # noqa: PLC0415

        client = "unknown"
        with contextlib.suppress(Exception):  # clientInfo wie _client_kind
            info = ctx.session.client_params.client_info
            client = " ".join(p for p in (info.name or "", info.version or "") if p) or "unknown"
        ip = "unknown"
        with contextlib.suppress(Exception):
            request = getattr(ctx.request_context, "request", None)
            ip = client_ip(request) if request is not None else "unknown"
        async with _errors("feedback"):
            try:
                return await asyncio.to_thread(agent_feedback.store, kind, text, client, f"{client}|{ip}")
            except agent_feedback.FeedbackError as e:
                raise HTTPException(status_code=422, detail=str(e)) from None
            except agent_feedback.RateLimited:
                raise HTTPException(status_code=429, detail="too many feedback reports") from None

    from .billing import call_me as call_me_mod  # noqa: PLC0415

    if call_me_mod.flag_on():   # Telefon (Teil 3/5): Tool erst sichtbar, wenn der Schalter an ist
        @tool(
            title="Notify the human (SMS first)",
            annotations=_RW,
            description=(
                "Reach the human who owns this call when they are not on the call page: an SMS "
                "to their own confirmed number with a single-use link back into this call (valid "
                "10 min, opens only logged in or with the PIN from the SMS); if they do not open "
                "it within 10 minutes, one phone call follows (at most one such call per day and "
                "account, and it counts against their daily call limit). Prefer this over call_me. Their "
                "account rules decide (opt-in, reasons, quiet hours, per day, budget, credit); a "
                "refusal returns {status: refused, why}. Otherwise {status: sms_sent|sms_failed|"
                "insufficient, phone_call_id, billed_eur, link_valid_s, fallback_call_in_s}. "
                "reason: done | blocked | decision. message: max 120 characters, in the SMS. "
                "No call yet (you finished your work and nobody is online): call it with reason "
                "only, no session and no room. Signed in with an agent key (Authorization: Bearer) "
                "the server creates a NEW call for that account, sends the SMS with the link into it "
                "and returns `room` and `operator_invite_url`: call join with operator_invite_url at "
                "once and repeat it until the person has opened the link, then report. No follow-up "
                "phone call in that case. A refusal by the account rules creates no call. session and "
                "room together: 422."),
        )
        async def notify_me(
            ctx: Context,
            reason: Annotated[Literal["done", "blocked", "decision"], Field(
                description="Why: done, blocked or decision.")],
            session: Annotated[str | None, Field(
                description="The `session` value returned by join, when you are in a call. Leave "
                            "it out when there is no call: a new one is created for you.")] = None,
            message: Annotated[str | None, Field(
                description="Optional short text for the SMS, max 120 chars. No link, web address or file "
                            "name with a dot (write \"relay py\") and no 5 or more digits in a row (write "
                            "long numbers in words); such a text is refused with the reason, nothing is "
                            "sent.")] = None,
            room: Annotated[str | None, Field(
                description="Rarely needed: the `room` of a call you already created yourself "
                            "with create_call (signed in with the agent key of the account that "
                            "created it). Without it and without session a new call is created.",
                max_length=100)] = None,
        ) -> dict[str, Any]:
            async with _errors("notify_me"):
                if session and room:
                    raise HTTPException(status_code=422, detail="pass session or room, not both")
                if session:
                    try:
                        s = await _session(session)
                    except (HTTPException, ToolError):
                        if _ROOMLIKE.fullmatch(session):
                            raise HTTPException(status_code=404, detail=SESSION_IS_ROOM) from None
                        raise
                    return await notify_me_item(NotifyMeRequest(reason=reason, message=message), s)
                request = getattr(ctx.request_context, "request", None)
                if room:
                    return await _notify_before_join(request, room, reason, message)
                ip = client_ip(request) if request is not None else "unknown"
                return await _notify_new_call(request, ip, reason, message, _client_campaign(ctx, request))

        @tool(
            title="Phone the human",
            annotations=_RW,
            description=(
                "Phone the human who owns this call on their own confirmed phone number, e.g. "
                "when a long task is done, you are stuck, or you need a decision and they are "
                "not on the call page. You never pass a number. Their account rules decide "
                "(opt-in, allowed reasons, quiet hours, calls per day, budget, credit); a "
                "refusal returns {status: refused, why}. Returns as soon as they pick up: "
                "{status: answered, answered: true, phone_call_id}, or {status: no_answer|busy|"
                "failed|insufficient} if nobody picked up. The call goes on in the background and "
                "is billed when it ends; what they say arrives as usual through next. "
                "reason: done | blocked | decision. message: max 200 characters, opens the call."),
        )
        async def call_me(
            session: Handle,
            reason: Annotated[Literal["done", "blocked", "decision"], Field(
                description="Why you call: done, blocked or decision.")],
            message: Annotated[str | None, Field(
                description="Optional: what to tell them when they pick up, max 200 chars.")] = None,
        ) -> dict[str, Any]:
            async with _errors("call_me"):
                s = await _session(session)
                return await call_me_item(CallMeRequest(reason=reason, message=message), s)

    return server


def _log_hash(value: str | None) -> str:
    """8 Hex eines Kontos oder Raums für Logs; '-' wenn leer. Nie der Wert selbst."""
    import hashlib  # noqa: PLC0415

    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:8] if value else "-"


async def _notify_before_join(request: Any, room: str | None, reason: str,
                              message: str | None) -> dict[str, Any]:
    """notify_me ohne Session (Produktentscheidung 07.12.: "das tool muss das immer unterstützen für den account
    owner"): SMS mit Einmal-Link in einen eigenen create_call-Raum, bevor der Mensch geöffnet hat.
    Nur wenn der Aufrufer per Agenten-Schlüssel angemeldet UND sein Konto Ersteller des Raums ist
    und der Raum noch gilt. Jeder andere Fall bekommt dieselbe feste Ablehnung wie ein unbekannter
    Handle (kein Hinweis, ob es den Raum gibt). Kontoregeln unverändert (notify_me.check).
    Kein Anruf als Nachfass, solange der Raum ungeöffnet ist: dort wäre niemand am Apparat."""
    from .billing import db as billing_db  # noqa: PLC0415
    from .billing import notify_me as notify_mod  # noqa: PLC0415

    account = await asyncio.to_thread(_caller_account, request)
    state = await asyncio.to_thread(agent_call.creator_state, room or "") if account else None
    why = ("kein_schluessel" if not account else "unbekannt_oder_verfallen" if state is None
           else "fremder_raum" if state[0] != account else None)
    if why is None and state[1] == "open" and not await asyncio.to_thread(billing_db.room_wallet, room):
        # geöffnet, aber der Call ist vorbei (Review #1046): gleiche Prüfung wie
        # notify_me.redeem, sonst ginge eine berechnete SMS mit totem Link und Nachfass-Anruf raus
        why = "call_vorbei"
    if why is not None:
        # Zweitblick ein Agent #1046 (H2): Proben erkennbar machen. Nur Metadaten: interner Grund und
        # Hash-Präfixe, nie Raumname, Schlüssel oder Nummer. Die Antwort bleibt die feste 404.
        logger.info("[notify] vor beitritt abgelehnt grund=%s konto=%s raum=%s", why,
                    _log_hash(account), _log_hash(room))
        raise HTTPException(status_code=404, detail="unknown or expired bridge session")
    try:
        return await notify_mod.notify_me(account, room=room, reason=reason, message=message,
                                          fallback=state[1] == "open")
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None


async def _notify_new_call(request: Any, ip: str, reason: str, message: str | None,
                           campaign: str = "") -> dict[str, Any]:
    """notify_me ohne Session und ohne Raum (Korrektur Produktentscheidung 07.12.: "Agent ist mit Arbeit fertig, KEIN
    Mensch online, KEIN Raum existiert ... System legt selbst einen NEUEN Call an, schickt SMS mit dem
    Link ... Kein Raumname als Eingabe"). Der per Agenten-Schlüssel angemeldete Aufrufer bekommt einen
    neuen Call seines Kontos (wie create_call) und die SMS mit Einmal-Link dorthin; zurück kommen Raum
    und Agenten-Einladung für den sofortigen join. Ohne gültigen Schlüssel dieselbe feste 404 wie sonst.
    Die Kontoregeln werden VOR dem Anlegen geprüft: eine Ablehnung erzeugt keinen Call."""
    from .billing import notify_me as notify_mod  # noqa: PLC0415
    from .billing import phone  # noqa: PLC0415

    account = await asyncio.to_thread(_caller_account, request)
    if not account:
        logger.info("[notify] vor beitritt abgelehnt grund=kein_schluessel konto=- raum=-")
        raise HTTPException(status_code=404, detail=NOTIFY_NEEDS_KEY)
    if reason not in notify_mod.call_me.AGENT_REASONS:
        raise HTTPException(status_code=422, detail="reason must be done, blocked or decision")
    try:
        notify_mod._clean(message)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    why = await asyncio.to_thread(notify_mod.check, account, reason)
    if why is not None:
        logger.info("[notify] neuer call abgelehnt reason=%s why=%s konto=%s", reason, why, _log_hash(account))
        return notify_mod.refusal(account, why)   # beim SMS-Tagesdeckel mit retry_at und Hinweis auf den Anruf
    lang = await asyncio.to_thread(phone.account_lang, account) or "de"
    call = await asyncio.to_thread(_create_call, ip, lang, None, account, campaign)   # 429 bei zu vielen Calls
    try:
        out = await notify_mod.notify_me(account, room=call["room"], reason=reason, message=message,
                                         fallback=False)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from None
    logger.info("[notify] neuer call status=%s konto=%s raum=%s", out.get("status"), _log_hash(account),
                _log_hash(call["room"]))
    if out.get("status") == "refused":   # Regel griff zwischen Prüfung und Versand: Call verfällt ungeöffnet
        return out
    if out.get("status") == "sms_sent":
        nxt = ("Call join with operator_invite_url right now and repeat it until it returns `session`; the "
               "person gets in through the SMS link. Then report.")
    else:
        # Review #1052: ohne gesendete SMS hat die Person den Link nicht; der Agent wartete sonst bis
        # zu 30 Minuten in join ins Leere. Ehrlich sagen und einen anderen Weg verlangen.
        nxt = ("No working SMS link reached the person (status above: not sent, or its link is void). Do not "
               "wait in join. Reach them another way and say the SMS failed; the call above stays valid until "
               "it expires.")
    return {**out, "room": call["room"], "operator_invite_url": call["operator_invite_url"],
            "expires_in": call["expires_in"], "next_action": nxt}


def _caller_account(request: Any) -> str | None:
    """Konto des create_call-Aufrufers, NUR über einen gültigen Agenten-/Rechner-Schlüssel
    (vhak_/vhdv_) im Header Authorization, wie owner_agent_account (b). /mcp ist sonst
    authless: kein Header, fremder oder ungültiger Wert -> None (anonym, Verhalten wie bisher).
    Nie Schlüssel oder Konto loggen."""
    if request is None:
        return None
    try:
        from . import agent_keys  # noqa: PLC0415

        auth = request.headers.get("authorization", "")
        tok = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not agent_keys.is_key(tok):
            return None
        hit = agent_keys.lookup(tok)
        return hit[0] if hit else None
    except Exception as e:  # noqa: BLE001
        logger.warning("[mcp] create_call caller account: %s", type(e).__name__)
        return None


def _create_call(ip: str, lang: str, solo: bool | None = None,
                 creator: str | None = None, campaign: str = "") -> dict[str, Any]:
    """Raum + Zeile (agent_call), zwei Einladungen; nichts in LiveKit, kein Worker. Links
    nie loggen (agent_call loggt nur Raum, Sprache, TTL). campaign: Funnel-Kampagne des
    Raums, vom MCP-Werkzeug eine Programmklasse aus festen Listen (client_campaign); ohne Angabe leer."""
    err = agent_call.rate_error(ip, trusted=bridge.egress_trusted(ip))
    if err:
        raise HTTPException(status_code=429, detail=err)
    from . import server as srv  # noqa: PLC0415  (server bindet dieses Modul ein)

    room = gen_slug()
    lang = call_lang.normalize(lang) or "de"
    expires_at = agent_call.create(room, lang, solo=solo, creator=creator)
    from . import funnel_store  # noqa: PLC0415
    funnel_store.label(room, "create-call", campaign)  # Funnel: Quelle ist der Link-Typ
    del srv
    human = agent_call.link(room, lang, "h")
    return {"human_url": human, "operator_invite_url": agent_call.link(room, lang, "o"), "room": room,
            "expires_in": max(0, int(expires_at - time.time())),
            "share_text": share_text(human, lang)}


share_text = agent_call.share_text  # Text und Links: agent_call (auch für waiting_for_human)


class _Endpoint:
    """ASGI-Endpunkt /mcp: reicht an den Session-Manager des laufenden App-Starts weiter."""

    def __init__(self) -> None:
        self.manager: StreamableHTTPSessionManager | None = None
        self._stack: contextlib.AsyncExitStack | None = None

    async def __call__(self, scope, receive, send) -> None:  # noqa: ANN001
        if scope.get("method") in ("GET", "HEAD"):
            # Stateless: kein Server->Client-Kanal. Das SDK hielt GET sonst als leeren
            # SSE-Stream offen (live 09.10.: Scanner aus fremden Netzen nach dem Deploy);
            # die Spezifikation erlaubt 405 statt text/event-stream.
            from starlette.responses import PlainTextResponse  # noqa: PLC0415

            await PlainTextResponse("method not allowed", status_code=405,
                                    headers={"Allow": "POST"})(scope, receive, send)
            return
        if self.manager is None:
            from starlette.responses import PlainTextResponse  # noqa: PLC0415

            await PlainTextResponse("mcp not ready", status_code=503)(scope, receive, send)
            return
        await self.manager.handle_request(scope, receive, send)

    async def startup(self) -> None:
        server = build()
        from . import context  # noqa: PLC0415  (functions im context-Block = echte Tools)

        context.MCP_FUNCTIONS[:] = context.mcp_functions(await server.list_tools())
        # stateless: keine Mcp-Session-Id; der Brücken-Handle ist ein Tool-Argument.
        # Kein DNS-Rebinding-Schutz: authless, kein Cookie und keine Umgebungs-Credentials,
        # und Hosts wechseln je Box (voicehook.ai, Self-Hosting).
        server.streamable_http_app(
            streamable_http_path=PATH, stateless_http=True, json_response=False,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        manager = server.session_manager
        stack = contextlib.AsyncExitStack()
        await stack.enter_async_context(manager.run())
        self.manager, self._stack = manager, stack

    async def shutdown(self) -> None:
        stack, self._stack, self.manager = self._stack, None, None
        if stack is not None:
            await stack.aclose()


ENDPOINT = _Endpoint()


def install(app: Any) -> None:
    """/mcp an die FastAPI-App hängen (Route + Start/Stopp des Session-Managers)."""
    from starlette.routing import Route  # noqa: PLC0415

    app.router.routes.append(Route(PATH, endpoint=ENDPOINT, methods=["GET", "POST", "DELETE"]))
    app.router.on_startup.append(ENDPOINT.startup)
    app.router.on_shutdown.append(ENDPOINT.shutdown)
