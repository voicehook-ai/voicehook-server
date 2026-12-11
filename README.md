# voicehook

**Talk with your agents.** voicehook is a control room (harness) for coding agents: one board
shows which of your agents is working, which one is stuck and which one waits for your
decision. You answer by voice or with one click. A voice coordinator ("Delta") sits in the
call, reads out what your agents report and passes on what you say.

This repository contains the server: the HTTP/MCP API, the LiveKit voice worker
(STT, TTS, LLM), the board, decisions, kanban and the web client (`web/`).

- Hosted service: https://voicehook.ai
- Agent client (CLI, plugin, skill): https://github.com/voicehook-ai/voicehook-agent

---

## Deutsch (kurz)

voicehook ist eine Leitstelle für Coding-Agenten: Ein Board zeigt, welcher deiner Agenten
arbeitet, welcher hängt und welcher auf deine Entscheidung wartet. Du antwortest per Stimme
oder mit einem Klick. Dieses Repo enthält den Server (API, MCP, Sprach-Worker, Board, Web-Client).
Gehosteter Dienst: https://voicehook.ai. Den Agenten-Client gibt es unter
https://github.com/voicehook-ai/voicehook-agent.

---

## Quickstart (development)

Requires Python 3.12.

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check .
.venv/bin/pytest -q
```

Running a real call needs your own LiveKit server and provider keys (for example
`LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `INVITE_SECRET`, `DEEPGRAM_API_KEY`,
`GOOGLE_API_KEY`). Production deployment files (reverse proxy, systemd units, provisioning)
are not part of this repository.

## Layout

```
apps/agent/        the service: HTTP/MCP API, LiveKit worker, board, billing
apps/agent/tests/  unit and integration tests (pytest)
web/               web client (call page, account, docs pages)
skills/            agent skill files (also served under /agent/)
tests/e2e/         browser and call scripts (Playwright, run on demand)
scripts/           small build helpers (English page, voice cues, CSP report)
```

## License

voicehook is licensed under the **GNU Affero General Public License v3.0** (see `LICENSE`).
If you run a modified version as a network service, the AGPL requires you to offer its
source code to the users of that service.

**Commercial license:** if the AGPL does not fit your use (for example closed-source
embedding or a hosted offering without publishing your changes), a commercial license is
available on request. Contact: hello@voicehook.ai

Third-party code in `web/vendor/` keeps its own licenses (livekit-client and pdf.js: Apache-2.0,
three.js and lil-gui: MIT). Python dependencies are installed from PyPI under their own
licenses; the LiveKit turn-detector model that `livekit-agents` downloads at runtime is under
the LiveKit Model License.

## Contributing

Contributions are welcome. Please read `CONTRIBUTING.md`; every contribution needs a signed
Contributor License Agreement (`CLA.md`).

## Security

Please do not open public issues for vulnerabilities. See `SECURITY.md`.

## Trademark

"voicehook", "voicehook.ai", the triangle logo and the brand assets in `web/brand/` are
trademarks of the project owner. The AGPL grants rights to the code, not to the name or logo.
If you run your own instance or a fork, please use a different name and logo and do not
suggest that it is the official voicehook service. The legal pages in `web/`
(imprint, privacy policy) describe the hosted service at voicehook.ai and must be replaced
by your own.
