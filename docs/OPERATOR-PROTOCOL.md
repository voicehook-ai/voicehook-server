# Operator protocol (voicehook v4)

The agent-facing protocol is public and lives in ONE file:
[`web/agent/OPERATOR-PROTOCOL.md`](../web/agent/OPERATOR-PROTOCOL.md), served at
https://voicehook.ai/agent/OPERATOR-PROTOCOL.md (static, served from `web/`).
Edit it there. The agent-facing file stays short: it must not name code
paths, env vars, cost factors or admin switches (`apps/agent/tests/test_operator_protocol_public.py`).

## Implementation notes

Implementation details that agents do not need. Source of truth is the code on `main`:
`apps/agent/relay.py`, `server.py`, `worker.py`, `live.py`, `gate.py`, `speaker.py`,
`budget.py`, `bridge.py`.

- Operator invite: `VH_REQUIRE_OPERATOR_INVITE` (default `0`, transition period): without a
  valid `op_invite` the token/bridge join still works and is logged as legacy join; `1` = 403.
  Code: `apps/agent/bridge.py`, `apps/agent/bridge_routes.py`.
- Agent chip (Produktentscheidung 09.10.2026): `apps/agent/chip.py` holds `EMOJIS` (150, MCP enum),
  `LABEL_MAX` = 22 graphemes (own counter, no extra package) and the 422 texts. Label path:
  `JoinRequest.label` (alias `name`) -> `bridge_routes.join_label` -> `vh.name`; `/api/token`
  takes `label=` with the same check (legacy `name=` from the CLI stays unchecked, capped at
  64 like before). Emoji path: `operator.status` field `emoji`, validated and stamped with
  `emoji_at` in `bridge_routes.status_emoji` (state on `bridge.Session`, not persisted across a
  restart; the worker's board cache replays the last board incl. emoji). CLI agents publish
  `operator.status` directly: no server check, the browser only shows one pictographic
  grapheme. Browser: `vhAgentChipText` / `vhOpEmojiOn` / `vhOppHead` in `web/voice.html`,
  switch `#btn-agemoji`, localStorage `vh-agent-emoji-v1` = `0` when off (default on).
- Cards (`show`, Produktentscheidung 10.10.2026): `apps/agent/cards.py` (limits, link and image checks by
  magic bytes, `ImageStore` in memory: 20 per room, 200 global, 6 h, never on disk) and
  `bridge_routes.show_card` / `GET /api/card/<room>/<id>?e=&s=` (HMAC over room+id+expiry with
  `INVITE_SECRET`; other room -> 403; `Content-Security-Policy: sandbox`, `nosniff`). Text,
  code and link cards travel as `operator.card`; the worker's `BoardCache` keeps the last 20 per
  call (`CARD_TOPIC`) and replays them to a human who (re)joins. Image cards carry an invisible `context` (full text of the image, `cards.CONTEXT_MAX` = 4000; `show` image without it = 422): the worker (`cardctx.py`) puts it into Delta's prompt, the replay to browsers drops it, a context-less image gets a one-time transcription by the worker. `show(panel)` publishes the
  same `delta.ui` packets as the voice control (`via: "agent"`, only to humans; `none` = three
  close packets). Logs carry only kind, length and seq. Browser: `vhCardOn`/`vhCardsRender`/
  `vhCardsOpen` in `web/voice.html` (textContent only, links http(s) only, images only via
  `<img>` from `/api/card/`), preview `#vh-cards-pv` top left, overlay `#vh-cards`.
- Decision Board (Produktentscheidung 10.10.2026): `apps/agent/decisions.py` (Board = pure state with
  injected clock, Hub = worker wiring). The worker is the only authority: bridge/MCP
  `decide` -> `Session.decide` -> LiveKit RPC `vh.decide` to the voice-ai participant (kind 4,
  timeout `DECIDE_TIMEOUT_S` 8 s, no worker -> 503); the caller identity comes from LiveKit,
  which is the 403 check. Browser votes on `delta.decide` (humans only), state to humans on
  `delta.decisions` (one packet per item, reset + replay on join and on `{get:true}`), result
  `operator.decision` with `destination_identities=[creator]`. Voice: `parse_voice` (full-match
  patterns DE/EN, bare "ja"/"nein" only with a number word; own answer `other` only by voice with
  a fixed prefix, never by click), routed like the takt switch
  (transcript final only to humans, `RelayAgent.operator_decision` -> fixed `session.say`,
  StopResponse); off in live mode. Logs: `[decide] create|update|delete n= open= total= q_len=
  options=` and `[decide] decided|changed|taken n= via=`, never texts or names.
- Bridge sessions are stored hashed in `bridge.sqlite` (`bridge_store.py`, `bridge_restore.py`).
  `VOICEHOOK_BRIDGE_LIVEKIT_URL` overrides the LiveKit URL the server uses (default `LIVEKIT_URL`).
  Global cap: 100 bridge sessions in total.
- Bridge `stale_error` (Produktentscheidung 08.10.2026): `VOICEHOOK_BRIDGE_STALE_ERROR_S` (60, 0 = off),
  `Session.stale_error` in `bridge.py`; "working" = board `doing`/`open`, bridge say within 300 s
  or no board ever beyond the threshold. Not rate-limited on purpose (every `next`). Ages are
  in-memory per process: after a restart (`bridge_restore`) they count from the restore.
  `POST /api/bridge/activity` keeps a 15-line ring per session, own bucket (20 per 10 s) so a
  hook firing per tool call never starves says, and does not `touch()` (a hook alone must not
  keep an orphaned session alive).
- Stale status visible (Produktentscheidung 08.10.2026, stage 3 A): `VOICEHOOK_STALE_VISIBLE_S` (180, 0 = off),
  `apps/agent/stalestand.py`. Same "working" rule as `stale_error`; no board/log update for longer
  -> agent chip shows "Stand N Min alt" (`web/voice.html`, fixed 180 s there), and a status
  question gets a fixed sentence from Delta ("<Name> hat seit N Minuten keinen Stand gemeldet,
  zuletzt hieß es: ...") instead of a model answer. Also the board-age note threshold
  (`relay.BOARD_STALE_S`, was 300). No say blocking, no substitute lines.
- Call length: optional admin cap `VH_MAX_CALL_SECONDS` (unset = off, `expires_in` null).
  No-human timeout `VH_IDLE_NO_HUMAN_SECONDS` (default 120); with an operator in the room after an
  unexpected drop of the last human `VH_IDLE_NO_HUMAN_AGENT_SECONDS` (default 300).
- Delta core: `apps/agent/core.py`. Board budget `VOICEHOOK_BOARD_BUDGET` (2000). Activity feed
  budget `VOICEHOOK_ACTIVITY_BUDGET` (800), intervals `VOICEHOOK_ACTIVITY_INTERVAL_S` (5) and
  `VOICEHOOK_ACTIVITY_INTERVAL_LIVE_S` (20; in Live every update is a turn that costs the whole
  context). Own topic instead of a board field: the board is curated per task change, the feed is
  mechanical and frequent; mixing them would overwrite the board or compete for its rate limit.
- Status takt (`apps/agent/statustakt.py`, pipeline only, Produktentscheidung 08.10.2026): logic per room
  in `StatusTakt` (injected clock), gating + speaking in `relay.py` (`status_takt_tick`, worker
  polls every 1 s), answer phrases `parse_takt` (code, no LLM). Env: `VOICEHOOK_STATUS_TAKT_MINUTE_S`
  (60), `VOICEHOOK_STATUS_TAKT_5MIN_S` (300), `VOICEHOOK_STATUS_TAKT_EVENT_S` (60, min gap in
  event mode), `VOICEHOOK_STATUS_TAKT_FRESH_S` (60, max age of an item), `VOICEHOOK_STATUS_TAKT_QUIET_S`
  (2, user silence), `VOICEHOOK_STATUS_TAKT_ASK_QUIET_S` (8, the question waits until no
  operator say is queued and the last one was queued/spoken at least this long ago; #196).
  Constants: 5 s after an unanswered user turn, question at the latest 8 s after join (else
  after the first operator say = greeting); an aborted question (operator say, barge-in) is
  retried after 60 s at the earliest, at most 2 attempts per session, then never again (log
  `frage aufgegeben versuche=2`, takt stays off); short answers ("gar nicht")
  only 60 s after the question, skip if an operator say within 10 s covers 50 % of the key
  terms. Takt sentences are a Delta turn (`session.generate_reply(instructions=...)`, marker
  `[Status-Takt]`, `RelayAgent.llm_node` puts it last, no wait line, cut after one sentence,
  outfilter applies); question and confirmation are fixed `session.say`. Takt phrases go to
  humans only on `transcript`. Logs `[status-takt] modus=… / gesprochen / übersprungen grund=…`
  without line contents.
- Call-panel control "Delta gibt Statusupdates:" (09.10.2026): browser <-> worker topic
  `delta.takt` (humans only, never operators). Browser sends `{stage}` (`off|ask|5min|live`),
  `{every_min:N}` (1..60, remembered value without a stage), `{every_sec:N}` (10..59, remembered
  seconds takt) or `{get:true}`; worker answers `{stage, every_min, every_sec, user_set, active}` (+ `via:"voice"` after a voice switch, browser then
  shows the confirmation) to humans on start, on a human join, on `get` and on every change.
  `off` = takt off + no `status_request` (also voice "Updates aus"), `ask` = takt off with
  `status_request` (today's default), `5min`, `live` = event mode. Voice-only values: every
  minute, every N minutes (2..60, mode `min:N`, bare "zehn Minuten" only right after the
  question), half hour, hourly, every N seconds (10..59, mode `sec:N`, Produktentscheidung 16.10.2026: "alle
  15 Sekunden"; under 10 s a takt sentence plus the pause check leaves the user no room; bare
  "fünfzehn Sekunden" only right after the question); the panel shows them as an extra pill. Any choice counts as
  the answer to the takt question. Browser keeps the last value (stage, `every:N` or `sec:N`) in
  localStorage `vh-takt-v1` and sends it when the worker reports `user_set:false` (new call),
  except `ask`: it is the default state, and replaying it counted as the answer, so Delta never
  asked (16.10.2026, room FX3U, log `regler stufe=ask` 0.6 s after the join).
  Log `[status-takt] regler stufe=…|every_min=…|every_sec=…`.
- Panels per voice (10.10.2026, `uivoice.py`): "zeig mir das Statusboard", "Log ausblenden",
  "show me the status board", "hide the activity log", "zeig Board und Log". Code decides
  (short utterance, exactly one direction, board/log/beide, filler words only), never the
  model; "das Statusboard ist gut" is a normal turn. Normal mode with an agent in the room
  only. Worker sends topic `delta.ui` `{panel:"board"|"log", open:bool, via:"voice"}` to the
  humans (one packet per panel), Delta says a fixed sentence ("Statusboard ist offen."), the
  turn is not forwarded to operators (like takt phrases). Browser: same state as a click
  (`vhOppSet`), short toast; accepts the topic only from the worker, agent participants
  (vh.role=agent, bridge/MCP) or the server (no participant), never from another browser;
  unknown `panel` values are ignored (reserved: `cards`). Log `[ui-voice] board=auf …`.
- Delta addressed directly (10.10.2026, `delta_turn.py`, hook `on_delta_addressed` from the
  addressing turn): aliases from `addressing.py` ("Data", "Della", ...). After stripping the
  address Delta handles takt ("keep me updated", "halt mich auf dem Laufenden", every N min)
  and panels itself (fixed sentence, panel follows via `delta.takt`/`delta.ui`); questions
  about the status are a normal Delta turn from the boards, WITHOUT `operator.status_request`;
  a task for an agent: Delta never refuses (Produktentscheidung 19.10.2026), says "Ich prüfe das gerade." /
  "I'm checking that right now." (`delta_turn.route_line`) and the user event in `next` carries
  `routed_by_delta: true` + `addressed_to_you: true` (`bridge.address_fields`,
  `delta_turn.routed_to_agent`), so the agent does it. Logs only the branch.
- Say queue: no expiry by time any more (23.10., `VOICEHOOK_SAY_STALE_S` removed). A say leaves the queue only when spoken, superseded (`overwrite`/`revise`, board `done`) or stopped by the user.
- Continuation (27.10.2026, `worker.OperatorReactions`, `bridge.user_turn_event`): a further user fragment before the operator reacted (no `operator.say` since the last turn sent to it) goes to THAT operator as `continues: <previous turn_id>` with `text` = whole turn so far; event-based, no timer. Reacted = normal new turn. Log: `[user-turn] ... continues=1` (metadata only). `user` events now carry `turn_id`.
- Keine starren Zeit-/Anzahl-Limits, nur inhaltliche Regeln (Produktentscheidung 23.10.): removed `VOICEHOOK_AUTO_SAY_GATE`, `VOICEHOOK_AUTO_SAY_GAP_S`, `VOICEHOOK_AUTO_SAY_REPEAT_S`, `VOICEHOOK_IDLE_CARD_MIN`, `VOICEHOOK_BOARDREAD_HELPER_GAP_S`, `VOICEHOOK_BOARDREAD_MAX_AGE_S`, `VOICEHOOK_STATUS_TAKT_EVENT_S`, `VOICEHOOK_SAY_STALE_S`, `VOICEHOOK_SAY_STALE_MAX_S`. Content rules only: same info never twice (content/seq/note id/card id), answered decisions never again, interrupted say back once (bundled by topic, with source reference). New delta-notes and show cards wake Delta (relay `_announce_tick`).
- Say queue: `VOICEHOOK_SAY_QUIET_MS` (600). Reason: livekit-agents 1.8.3 cuts the running output
  whenever the user starts talking or a turn ends (prod 02.10.2026: 3 of 16 says fully spoken).
  `revise` used to cut the running say and hold the new one up to 8 s (live bug 06.10.).
- Operator voices: Google Chirp3-HD, Delta `VOICEHOOK_TTS_VOICE` (default Charon), operator
  voice: wish `vh.voice`, else first free of FAVORITE_VOICES (Leda, Zephyr, Orus), then the
  rest without BLOCKED_VOICES (Produktentscheidung 07.10.2026). Packets of a sender not yet in the room
  (greet before participant_connected) are held by `SenderGate` up to 5 s, so the greet
  uses the operator voice, not Delta's; `session.say(text, audio=...)` with one TTS instance per
  voice (`apps/agent/opvoice.py`), pre-warmed at join; TTS metrics count into cost and wallet.
  Solo: every agent has its own voice, Delta speaks as each in first person (Inhaber
  20.10.2026; more agents may join, no 409). The first agent (`OperatorVoices.lead`) keeps
  ONE voice from the first word (bug 19.10.2026: greeting male, then female): its wish, else
  Delta's own (`pick_voice(solo=True)`); its says run through Delta's session TTS
  (`OperatorVoices.tts_for`), which `worker._solo_voice` sets to that voice (`solo.call_voice`,
  kept when the agent leaves). Every further agent gets its own free voice like non-solo and
  speaks through its own TTS (join announce too); a rejoin of the same agent (bridge identity
  with a new random suffix, `opvoice.agent_key`) gets its voice back. The lead leaves: the
  next agent leads, keeps its voice, the session TTS follows it. Non-solo: a say from a sender
  whose voice is not assigned yet gets it assigned on demand (`wish_of`), never Delta's.
  Live mode (Gemini Live) has one voice per session. Possible later: `session.say(text,
  audio=<Google TTS frames>)` in live mode; not built (context gap, Google SA credentials in
  the live worker, +200 to 400 ms). Only if multi-operator live calls become common.
- Pricing: `cost.eur` = real provider cost x factor (normal 3, live 2) plus VAT. Admin/operator
  rooms (exempt) also get `usd`, `basis`, `prices_as_of`. `low_balance`: free allowance 0.25 EUR
  real provider cost per UTC day and account/guest (shown as "about 10 minutes", live about 3);
  minutes = (free rest as customer price + balance) / customer price of the last 3 minutes.
- Live mode: worker `voice-ai-live`; `404` = `VOICEHOOK_LIVE_PUBLIC` off; rate limit shared
  with `/api/host-call`; monthly budget `VOICEHOOK_LIVE_BUDGET_USD_MONTH` (default 10 USD),
  per UTC month on the box, fail-closed (unreadable ledger = used up). The Delta core sits in
  the system instruction at connect time.
- Filters: speech filter `gate.py` (`VOICEHOOK_STT_GATE`, Silero VAD, 0.5 s pre-roll, 1 s
  hangover); speaker filter `speaker.py` (`VOICEHOOK_STT_DIARIZE`, Deepgram diarization,
  `VOICEHOOK_SPEAKER_MIN_S` 3 s, switch only at 2x speech within 30 s, reset per STT
  connection, segments without speaker info pass).
- Live user priority (#162): local Silero VAD in the live worker `VOICEHOOK_LIVE_LOCAL_VAD`
  (default on, `0` = off; only user_state, turn end and barge-in stay with Gemini). Emergency
  limit after user speech `VOICEHOOK_LIVE_REPLY_GRACE_MS` (3000). Covered check
  `VOICEHOOK_LIVE_SAY_COVERED` (default 0.6 of the key terms). An open Gemini user turn holds
  the queue at most 20 s (`LIVE_TURN_OPEN_MAX_S`).
- Live barge-in: livekit 1.8.3 ignores the local VAD as interrupter when the realtime model
  does turn detection, so the relay interrupts the current speech itself after
  `VOICEHOOK_LIVE_BARGE_IN_MS` (300) of continuous user speech (not if `allow_interruptions`
  is off). Off together with the local VAD (`VOICEHOOK_LIVE_LOCAL_VAD=0`).
- Say start limit `VOICEHOOK_LIVE_SAY_START_S` (live, default 4 s; pipeline 10 s), then one
  retry, then `dropped` reason `no_audio`. Emergency brake after audio start 2 s + 0.1 s/char, max 30 s.
- Live invite guard (07.10.2026, room solid-quiet-vivid-T24P): the guide from connect time stays
  in Gemini's context (no message removal), Delta kept saying "Hol jetzt mal deine KI dazu".
  The join turn now states "<Name> ist im Call und arbeitet. Fordere NIE dazu auf, eine KI
  einzuladen ..."; the guide's invite parts are conditional ("nur solange keine KI im Raum
  ist"). Code guard: `RelayAgent.transcription_node` checks Delta's live output transcript with
  `outfilter.is_invite_pitch` (DE/EN) while an agent is present and interrupts Delta's speech
  at once, log `[invite-guard]`. Operator says are never cut.
- vh.visual (emotion/shapes in the ring): `apps/agent/visual.py` (contract, validation, `TagStripper`,
  `ShapeLimiter`), Delta rule 9 in `core.py` (pipeline only, `VOICEHOOK_VISUAL_TAGS=0` switches it
  off), stripping in `RelayAgent._clean_stream` before FirstLine/TTS/transcript. Cost: about 110
  prompt tokens per answer (rule text, 433 chars) plus about 10 to 15 output tokens for the tags.
  Browser: experimental ring only (`web/lab/index.html` LAB_API `emotion`/`shape`/`shapeLabel`,
  uniforms `uEmoCol`/`uEmoK`/`uShapeK`, attribute `aShape`); `web/voice.html` receives `vh.visual`,
  runs the DE/EN lexicon (live mode, operator says without emotion) and the label pill. Test hooks
  `window.vhVisual(payload)`, `window.vhEmotion.state()`; E2E `tests/e2e/visual_lab.py`. The classic
  ring shows nothing. Known limit: Delta's history holds its answers without tags, so a long call
  may drift away from emitting them (no tags = no packet, nothing breaks).

## Helper liveness (server detector)

The server tracks `last_seen` per helper (every relay request and every `relay/next` long-poll, up to 25 s) and the age of each delivered but not yet acked answer (`POST /api/activity/relay/ack`). A helper is **stale** when
- `no_poll`: it polls `relay/next` but `last_seen` is older than `VOICEHOOK_HELPER_STALE_S` (default 90 s = three long-poll cycles plus 15 s network slack), or
- `no_ack`: a delivered answer stays unacked longer than `VOICEHOOK_HELPER_ACK_STALE_S` (default 60 s = two cycles; the ack follows consuming within one loop pass).

A helper that never polls (only writes board/feed) is judged by `no_ack` only. Any request or the ack makes it fresh again at once. Metadata only, no content.

- Page: `operator.status` (same topic as the board) with `{"op":"helper_liveness","helper":"<name>","id":"<identity>","state":"stale"|"alive","since":<unix>,"grund":"no_poll"|"no_ack"}`. `stale` is repeated every 60 s for late pages; the page renders the warning, `alive` removes it. The worker ignores these packets (no board).
- Main/router agent: `next` event `{"type":"helper_stale","topic":"operator.helper_stale","helper","since","grund"}` once when it turns stale, `{"type":"helper_fresh","topic":"operator.helper_fresh","helper"}` when it is back. Behind CLI WebRTC the pump delivers `{"kind":"helper_liveness","page":{...},"event":{...}|null}`: publish `page` on `operator.status` and queue `event` in your own `next`.
