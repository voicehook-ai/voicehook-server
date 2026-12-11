# E2E voice — real audio against the staging box

The deterministic mouthpiece-pipeline contract lives in
`apps/agent/tests/test_e2e_contract.py` (runs in every PR CI). This directory
is for the **real-audio** test that requires a deployed v4 box.

## Cutover gate (per PLAN-v4.md §Success criteria)

Before flipping DNS from v3 → v4, this MUST pass against the staging box:

```bash
LIVEKIT_URL=wss://rtc.staging.voicehook.ai \
LIVEKIT_API_KEY=...  LIVEKIT_API_SECRET=... \
DEEPGRAM_API_KEY=... GOOGLE_API_KEY=... \
INVITE_SECRET=...                                   \
  bash tests/e2e/run.sh
```

What `run.sh` does (when implemented end-to-end in v4.1):

1. Mint an invite + LK JWT against the deployed `/api/token`
2. Open a fake LK participant (livekit-api Python SDK)
3. Publish `tests/e2e/sample-de.wav` ("Hallo, kannst du mich hören?")
4. Wait ≤ 8s for a `transcript` event with `role: "user"` and text matching `/hallo|hören/i`
5. Push `senior.say` with "Ja, ich höre dich klar."
6. Wait ≤ 12s for the agent to emit audio (any frames) AND a `transcript` event with `role: "agent"` containing "ja"
7. Assert `agent.heartbeat` topic emitted at least once (NOT `transcript`)
8. Disconnect cleanly

## Why not in PR-CI by default

- Needs live API keys (Deepgram, Google) → ~$0.01 per run × every PR = $$
- Needs a running LK server with the v4 worker registered = box must exist
- Needs ~30s wall-clock per run

PR CI keeps the **contract** test (deterministic, 0 external deps, runs every
push). The real-audio test runs:
- On-demand (manually, with your own keys)
- Nightly against staging once deployed
- **Mandatorily before cutover**

## TODO before cutover

- [ ] Wire `tests/e2e/run.sh` (livekit-api SDK + WAV publish + transcript assert)
- [ ] Ship `tests/e2e/sample-de.wav` (10kB short clip, "Hallo, kannst du mich hören?")
- [ ] Run against staging box; capture log artifact on failure

## `purpose_banner.py` (offline, 0 cost)

Purpose hint `#vh-purpose` in web/voice.html at 320/390/1280 px plus a touch
phone (html.vh-phone): visible on first load, no overlap with the header, hidden
during a call, X dismisses it (localStorage `vh-purpose-dismissed-v1`), stays
hidden after reload, back after the key is removed, works without localStorage,
0 console errors. Serves web/ locally, /api/* is stubbed in the browser.

```bash
timeout 150 python3 tests/e2e/purpose_banner.py --shots /tmp/shots
timeout 60  python3 tests/e2e/purpose_banner.py --width 390 --web <old checkout>/web   # negative control: must FAIL
```

## `decision_board.py` (local, 0 cost)

Decision Board end to end: own livekit-server, the real API server in-process (bridge and
`/mcp`), a worker stand-in with the real `decisions.Hub` (RPC `vh.decide`), dev2 over REST,
Claude over MCP, humans in Chromium. Create (with and without options), click (thumbs, option,
change within 10 s), voice ("Daumen hoch" asks back, "Nummer eins Daumen runter" decides),
only the creator gets the `decision` event, a normal turn still wakes both (positive control),
403/422, reload replays the history, layout at 320/390/1280 x light/dark x DE/EN plus 560
without touch (bounding boxes, 0 console errors), no question/option/name text in any log.

```bash
LIVEKIT_SERVER_BIN=... timeout 900 python3 tests/e2e/decision_board.py /tmp/shots
```

## `bridge_curl_skill.py` (local, 0 cost)

A bridge agent using ONLY the curl lines of `skills/voicehook-join/SKILL.md`: both quickstart
blocks are read from the skill and run literally with bash (placeholders replaced, `D=… B=…;`
prefix as the skill says). Board, activity, emoji, a code card, an image card from a file
(`base64 < plan.svg`), two decisions (yes/no and options), `info`, `leave`; everything is
checked in Chromium, 0 console errors.

```bash
LIVEKIT_SERVER_BIN=... timeout 400 python3 tests/e2e/bridge_curl_skill.py /tmp/shots
```

## `live_transcript_lang.py` (real Gemini Live, costs a little)

Live mode, one call per language (en, de), each with its own worker from `--repo`: the live
greeting and one user sentence (Google TTS, cached). Checks only metadata: Delta lines in the
transcript (count, length), worker audio at the human (RMS segments), synchronizer warnings.
Cap 60 s per call after the worker joins, teardown in `finally`. Before the fix (10.10.) the
EN greeting had audio but no transcript line.

```bash
GOOGLE_API_KEY=... LIVEKIT_SERVER=... .venv/bin/python tests/e2e/live_transcript_lang.py --repo . --out /tmp/ltl
```

## `account_name.py` (local, 0 cost)

Name in calls: a signed-in browser sets its account name in the account popup (23 characters:
message without a request, the server answers 422), joins by invite, the bridge agent's peers
and Delta's participant list show the name, `decision.by` carries it, the own panel says "Du";
a guest without login decides as "Gast". All /api calls of the page hit the real API server.

```bash
LIVEKIT_SERVER_BIN=... timeout 300 python3 tests/e2e/account_name.py /tmp/shots
```
