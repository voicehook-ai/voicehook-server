"""Call-Kontext für Agenten: voicehook liefert ihn IMMER selbst (Produktentscheidung 10.10.2026), statt
sich auf geladene Skills zu verlassen ("the join did not tell me that the call is in
English, and it did not tell me the mode", opencode im EN-Call).

    context = {lang, mode, instructions, functions, rules, skill_url}

  lang          "de" | "en", aus den Raum-Metadaten (lang.py)
  mode          "normal" | "live" (server._room_mode: welcher Worker den Raum spricht)
  instructions  3-11 Sätze in der Call-Sprache, erster Satz = die Call-Sprache
  functions     was dieser Agent WIRKLICH aufrufen kann: MCP aus der Tool-Registry
                (mcp_server), Bridge aus den Routen von bridge_routes, CLI fest (die CLI
                gibt es nur in einer Version); Zusatzparameter wie status(+emoji)
  rules         Gesprächsregeln mehrerer Agenten aus multi-agent-rules.txt (zur Laufzeit
                gelesen, bei geänderter mtime neu, Englisch), sonst ein kurzer Ersatzsatz mit Link
  skill_url     ausführliche Anleitung für diese Oberfläche

join gibt ihn als `context` (plus `instructions` oben) zurück; ändert sich die Call-Sprache
im Call, kommt in `next` ein Ereignis {type: "context", context: {...}}. Kein Inhalt im Log.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger("voicehook.context")

SKILL_URLS = {"mcp": "https://voicehook.ai/agent/mcp/SKILL.md",
              "http": "https://voicehook.ai/agent/SKILL.md",
              "cli": "https://voicehook.ai/agent/SKILL.md"}
RULES_URL = "https://voicehook.ai/agent/MULTI-AGENT.md"
RULES_FILE = "multi-agent-rules.txt"
RULES_FALLBACK = ("Several agents may be in this call: read everything, answer only when you "
                  f"are addressed, otherwise stay silent and show your work on the board. {RULES_URL}")
# Zusatzparameter, die ein Agent kennen muss (nur wenn das Tool sie wirklich hat)
PARAM_HINTS = {"status": "emoji", "show": "panel"}
CLI_FUNCTIONS = ["say", "next", "status(+emoji)", "activity", "leave"]

# Pfadwahl (Produktentscheidung 19.10., Entscheidung "A"), wörtlich in jedem Kanal; Kanon
# web/agent/_snippets/which-path.md, CI tests/test_which_path.py. Teil der instructions für Bridge und CLI
# (MCP: sachliche Form in mcp_server), dazu bridge_routes.NOTICE.
WHICH_PATH = ("MCP/bridge = one agent in the call; activity lines are only what that agent writes by "
              "hand. For several agents/sessions on one machine working on one call, use the "
              "voicehook-agent CLI (pro): its multi-session relay + Claude Code hook feed the live "
              "activity log, status and decisions of ALL local sessions into the call automatically. "
              "MCP/bridge run on the server and cannot see the user's local sessions.")

# Sachliche Form für MCP-Tool-Beschreibungen und Server-INSTRUCTIONS (Directory: keine Befehle
# an den Agenten, test_mcp_directory._COMMANDS); CI prüft "cannot see the user's local sessions".
WHICH_PATH_FACT = ("MCP and bridge connect one agent to the call; activity lines are only what that "
                   "agent writes. For several agents or sessions on one machine in one call, the "
                   "voicehook-agent CLI (pro tool) feeds the live activity log, status and decisions "
                   "of all local sessions into the call automatically; MCP and bridge run on the "
                   "server and cannot see the user's local sessions.")

_INSTR = {
    "en": {
        "normal": "Mode normal: the voicebot speaks your say word for word.",
        "live": "Mode live: the voicebot says your say in its own words.",
        "rest": ("Read every next event completely, including operators_said, also on timeout. "
                 "Every user turn says who is meant: addressed_to (labels), addressed_to_you "
                 "(true/false). addressed_to_you false: stay silent and do nothing, no say, no "
                 "action, even if you could help (routed_by_delta: Delta handed you the request, "
                 "do it). addressed_by all: nobody named, everyone may answer, briefly and only "
                 "what no other agent already said (operators_said). to_kind helper: the person "
                 "spoke to your helper session `to`, the sentence is already in its inbox; info "
                 "only, do not do it yourself, wake that session if it is idle. Never "
                 "answer another agent's question to the person. Keep your status board current "
                 "with concrete items. Acknowledge every request from the person within 3 s with a "
                 "short say (e.g. 'On it, one moment'), THEN work; while working longer, send "
                 "activity lines. Send an activity line on every step, starting now. Call next "
                 "at least every 10 to 15 s, also while you work (split long work into steps); "
                 "exactly ONE next loop per agent, never two in parallel. On 5xx, "
                 "503 or a network error call join or next again after 2 s: the session stays valid."),
    },
    "de": {
        "normal": "Modus normal: der Voicebot spricht dein say Wort für Wort.",
        "live": "Modus live: der Voicebot sagt dein say in eigenen Worten.",
        "rest": ("Lies jedes next-Ereignis vollständig, auch operators_said, auch bei timeout. "
                 "Jeder Nutzer-Turn sagt, wer gemeint ist: addressed_to (Labels), "
                 "addressed_to_you (true/false). addressed_to_you false: schweig und tu nichts, "
                 "kein say, keine Aktion, auch wenn du helfen könntest (routed_by_delta: Delta hat "
                 "dir die Bitte gegeben, erledige sie). addressed_by all: niemand genannt, alle "
                 "dürfen antworten, kurz und nur, was kein anderer Agent schon gesagt hat "
                 "(operators_said). to_kind helper: die Person hat deine Helfer-Session `to` "
                 "angesprochen, der Satz liegt schon in deren Inbox; nur Info, nicht selbst "
                 "erledigen, die Session wecken, falls sie untätig ist. "
                 "Beantworte nie die Frage eines anderen Agenten an die Person. Halte dein "
                 "Statusboard mit konkreten Punkten aktuell. Bestätige jede Bitte der Person innerhalb "
                 "von 3 s mit einem kurzen say (z. B. 'Bin dran, einen Moment'), DANN arbeite; bei "
                 "längerer Arbeit activity-Zeilen schicken. Schick ab jetzt bei jedem Schritt eine "
                 "activity-Zeile. Ruf next mindestens alle 10 bis 15 s auf, auch während du "
                 "arbeitest (lange Arbeit in kleine Schritte teilen); genau EINE next-Schleife pro "
                 "Agent, nie zwei parallel. Bei 5xx, 503 oder Netzfehler join bzw. next nach 2 s erneut "
                 "aufrufen: die Session bleibt gültig."),
    },
}


# Produktentscheidung 16.10.: Calls erzeugt nur der Haupt-Agent der Session des Menschen, sonst bleibt der Link
# in einem Subthread (kurz, weil jeder join-Kontext sie trägt)
_MAIN_ONLY = {"en": "Never delegate create_call to a subagent: only the main agent your user talks to starts calls.",
              "de": "Delegiere create_call nie an einen Subagenten: nur der Haupt-Agent, mit dem die Person spricht, startet Calls."}


# Decision Board (Produktentscheidung 10.10.): "Status oder Decision-Board, nie beides"; nur wer decide hat.
# 19.10. (Inhaber): IMMER decide, auch bei Ja/Nein und Freigaben; nie nur per say gefragt.
_DECIDE = {"en": ("Every question the person decides (yes/no, A/B, approval, a value) ALWAYS goes "
                  "to decide (Decision Board), plus one short say; never only say, never into the "
                  "status board (progress only)."),
           "de": ("Jede Frage, die die Person entscheidet (Ja/Nein, A/B, Freigabe, ein Wert), kommt "
                  "IMMER in decide (Decision Board), dazu ein kurzes say; nie nur say, nie ins "
                  "Statusboard (nur Fortschritt).")}


# Pflichten direkt nach dem Join (Produktentscheidung 10.10., 89WL: Agenten vergaßen Gruß, Board, Feed).
# Nur Funktionen, die dieser Agent wirklich hat (functions aus der Registry bzw. den Routen).
_FIRST = {
    "en": (("say", "say: a short greeting now"),
           ("status", "status: fill doing, open, done"),
           ("activity", "activity: your first line"),
           ("decide", "decide: every question for the person, plus a short say; never only say, not into status open"),
           ("show", 'show with panel "board" (or "log" / "decisions") to open it for the person')),
    "de": (("say", "say: jetzt kurz begrüßen"),
           ("status", "status: doing, open, done füllen"),
           ("activity", "activity: deine erste Zeile"),
           ("decide", "decide: jede Frage an die Person, dazu ein kurzes say; nie nur say, nicht in status open"),
           ("show", 'show mit panel "board" (oder "log" / "decisions"), um es der Person zu öffnen')),
}
_FIRST_SENTENCE = {"en": "Do the first_actions in context at once, in this order.",
                   "de": "Erledige sofort die first_actions im context, in dieser Reihenfolge."}


def first_actions(lang: str, functions: list[str]) -> list[str]:
    have = {f.split("(", 1)[0] for f in functions}
    return [text for name, text in _FIRST["en" if lang == "en" else "de"] if name in have]


# Sprachwechsel im laufenden Call (langswitch.py): neuer Block ohne Join-Pflichten, sonst
# begrüßt der Agent erneut und füllt das Board noch einmal.
_SWITCH_SENTENCE = {"en": "The call language just changed to English. Keep working as before.",
                    "de": "Die Call-Sprache ist jetzt Deutsch. Arbeite weiter wie bisher."}


def instructions(lang: str, mode: str, decide: bool = False, switch: bool = False,
                 surface: str = "http") -> str:
    from .bridge import lang_line  # noqa: PLC0415

    key = "en" if lang == "en" else "de"
    t = _INSTR[key]
    parts = [lang_line(lang), (_SWITCH_SENTENCE if switch else _FIRST_SENTENCE)[key],
             t["live" if mode == "live" else "normal"], t["rest"], _MAIN_ONLY[key]]
    if decide:
        parts.append(_DECIDE[key])
    if surface in ("http", "cli"):  # Pfadwahl wörtlich englisch, auch im deutschen Block
        parts.append(WHICH_PATH)
    return " ".join(parts)


RULES_MAX_CHARS = 1000  # Obergrenze der Datei (Test); länger: komplett ausgeben, nur warnen


def _rules_paths() -> list[Path]:
    """Env VH_MULTI_AGENT_RULES (dann NUR diese Datei), sonst zuerst die ausgelieferte Kopie
    (/var/www/voicehook/agent: ein web-only-Deploy aktualisiert nur sie), dann Release/Repo."""
    env = os.environ.get("VH_MULTI_AGENT_RULES", "").strip()
    if env:
        return [Path(env)]
    rel = Path(__file__).resolve().parents[2]  # Release-Wurzel bzw. Repo
    return [Path("/var/www/voicehook/agent") / RULES_FILE, rel / "web" / "agent" / RULES_FILE,
            rel / "skills" / "voicehook-join" / RULES_FILE]


_RULES_CACHE: dict[str, tuple[float, str]] = {}


def rules() -> str:
    """multi-agent-rules.txt (Englisch), sonst der Ersatzsatz. Bei jedem Aufruf (join) nur
    ein stat: neu gelesen wird erst, wenn sich mtime ändert (web-only-Deploy ohne Neustart).
    Nie abgeschnitten; über RULES_MAX_CHARS nur eine Warnung mit der Länge."""
    for p in _rules_paths():
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        hit = _RULES_CACHE.get(str(p))
        if hit is None or hit[0] != mtime:
            try:
                text = p.read_text(encoding="utf-8").strip()
            except OSError:
                continue
            if len(text) > RULES_MAX_CHARS:
                logger.warning("[context] %s hat %d Zeichen (> %d)", RULES_FILE, len(text), RULES_MAX_CHARS)
            hit = (mtime, text)
            _RULES_CACHE[str(p)] = hit
        if hit[1]:
            return hit[1]
    return RULES_FALLBACK


rules.cache_clear = _RULES_CACHE.clear  # type: ignore[attr-defined]  (Tests)


def _hint(name: str, params: set[str]) -> str:
    h = PARAM_HINTS.get(name)
    return f"{name}(+{h})" if h and h in params else name


def mcp_functions(tools: list[Any]) -> list[str]:
    """Aus MCPServer.list_tools(): Name, ggf. mit Zusatzparameter."""
    return [_hint(t.name, set((t.input_schema or {}).get("properties", {}))) for t in tools]


def bridge_functions() -> list[str]:
    """Aus den Routen der Bridge (/api/bridge/<name>), ohne join und SSE-Strom."""
    from . import bridge_routes  # noqa: PLC0415

    seen: list[str] = []
    for r in bridge_routes.router.routes:
        name = getattr(r, "path", "").rsplit("/", 1)[-1]
        if name and name not in ("join", "events") and not name.startswith("{") and name not in seen:
            seen.append(name)
    return [("status(+emoji)" if n == "status" else n) for n in seen]


MCP_FUNCTIONS: list[str] = []  # beim Start von /mcp aus der Tool-Registry gefüllt (mcp_server)


def functions_for(surface: str) -> list[str]:
    if surface == "mcp":
        return list(MCP_FUNCTIONS)
    if surface == "cli":
        return list(CLI_FUNCTIONS)
    return bridge_functions()


def block(*, lang: str, mode: str, surface: str, functions: list[str] | None = None,
          switch: bool = False) -> dict:
    """Kontext für Agenten. switch=True: Sprachwechsel im laufenden Call, keine first_actions."""
    functions = functions_for(surface) if functions is None else functions
    return {"lang": lang, "mode": mode,
            "instructions": instructions(lang, mode, decide="decide" in functions, switch=switch,
                                         surface=surface),
            "first_actions": [] if switch else first_actions(lang, functions),
            "functions": functions, "rules": rules(), "skill_url": SKILL_URLS.get(surface, SKILL_URLS["http"])}
