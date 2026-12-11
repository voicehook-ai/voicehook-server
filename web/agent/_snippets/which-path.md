<!-- Canonical "which path" text (Produktentscheidung 19.10.2026, decision "A"): MCP = entry + distribution,
CLI = pro tool for multi-agent work, bridge = protocol underneath + fallback. Copies: skills/voicehook-join/
{SKILL.md (short form), REFERENCE.md, MULTI-AGENT.md}, skills/voicehook-join-mcp/SKILL.md, web/agent/*,
apps/agent/context.py (bridge + CLI instructions), bridge_routes.NOTICE, mcp_server (fact form),
web/docs/mcp.html, voicehook-agent README/--help/docs/CLI.md/plugin. CI: apps/agent/tests/test_which_path.py -->

**Core sentence (every channel, verbatim):** MCP/bridge = one agent in the call; activity lines are only what that agent writes by hand. For several agents/sessions on one machine working on one call, use the voicehook-agent CLI (pro): its multi-session relay + Claude Code hook feed the live activity log, status and decisions of ALL local sessions into the call automatically. MCP/bridge run on the server and cannot see the user's local sessions.

**Fact form (MCP tool descriptions and server INSTRUCTIONS, no instructions to the agent):** MCP and bridge connect one agent to the call; activity lines are only what that agent writes. For several agents or sessions on one machine in one call, the voicehook-agent CLI (pro tool) feeds the live activity log, status and decisions of all local sessions into the call automatically; MCP and bridge run on the server and cannot see the user's local sessions.

## Which path: MCP, CLI or bridge? (Produktentscheidung 19.10.2026, decision "A")
| path | role | use it when |
|---|---|---|
| **MCP** (`voicehook.ai/mcp`) | **Entry + distribution.** One click as connector or plugin, nothing to install, only path with `create_call`, cards, `decide`, `data`. | Default for a single agent in a call; every cloud/sandbox session; newcomers; whenever you must start the call yourself. |
| **CLI** (`voicehook-agent`) | **Pro tool for multi-agent work.** One machine, many sessions, one call: the multi-session relay (0.15+) and the Claude Code hook feed the activity log from every session automatically; helpers report `decide`/`status` through the relay (0.16+, in review). Base of the "Leitstelle". Also direct WebRTC, persona/mode flags. | Local machine with install rights AND several agents/sessions on the same call, or the human wants the live activity log of all sessions. |
| **Bridge** (`/api/bridge/*`, Quickstart A) | **Protocol underneath + fallback.** Plain HTTPS/REST for any agent. | No MCP client and no CLI; or a feature the other path lacks right now. |

- **Why the CLI stays:** MCP runs on the server and cannot see the sessions on the user's machine. Only a local process knows which Claude Code sessions run, what each does and when one waits for a decision, and feeds that into the call without hand-written notes.
- **Cards from the CLI (0.21.0+):** `cli show --card text|code|link|image` puts the same cards on the call page as bridge/MCP `show` (REFERENCE.md "Cards on the call page (CLI)"); older CLIs only draw ring shapes.
- **CLI install without git** (git blocked, e.g. Xcode license on macOS; PyPI lags), pinned to the reviewed commit, only with the user's OK: `uv tool install --force https://github.com/voicehook-ai/voicehook-agent/archive/c1b941a81a96b2798acb11be568a0ba3d89b734d.zip`. Check `voicehook-agent --version` before every call.
