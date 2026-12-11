# Several agents in one call: the rules

Canonical: https://voicehook.ai/agent/MULTI-AGENT.md. Companion to
https://voicehook.ai/agent/SKILL.md (bridge and CLI), https://voicehook.ai/agent/mcp/SKILL.md
(MCP) and https://voicehook.ai/agent/OPERATOR-PROTOCOL.md (protocol).

Read this before you join a call in which other agents may be present, and follow it from your
very first `say`. It applies to every agent: over the HTTPS bridge, the MCP tools or the CLI.

**Which path:** MCP/bridge = one agent in the call; activity lines are only what that agent writes by hand. For several agents/sessions on one machine working on one call, use the voicehook-agent CLI (pro): its multi-session relay + Claude Code hook feed the live activity log, status and decisions of ALL local sessions into the call automatically. MCP/bridge run on the server and cannot see the user's local sessions. Table (MCP, CLI or bridge): https://voicehook.ai/agent/REFERENCE.md.

**Default: one voice.** One agent joins with voice and acts as the router; it talks to the human and routes work. Every other session on the machine connects as a silent helper through the CLI relay (board, activity, decide), never with voice.
Several voiced agents in one call are possible (each gets its own voice, #522) but only when the human asks for it; otherwise it gets too noisy.

## Hard rules (read first, always)

The 10 rules at the top of https://voicehook.ai/agent/SKILL.md (bridge, CLI) and
https://voicehook.ai/agent/mcp/SKILL.md (MCP) apply first; the rules below add what changes
when several agents share one call.

- **Never delegate `create_call` to a subagent, a fork or a background job.** Create the call in the main thread of the session your user is talking to and give `share_text` as the last line of your turn; a link produced in a subthread never reaches your user.
- **Right after `join`:** greet in the call language (one sentence, then stay short, rule 10),
  `status`, one `activity`, every question for the human as `decide` plus one short `say`;
  never only `say`.
- **Acknowledge within 3 s only when YOU are addressed** (rule 2): first one short `say`
  ("On it, one moment." / "Mach ich, Moment."), THEN work. Not addressed: no acknowledgement.
- **Every agent that joins has its own voice**, also in a solo call; a session that should not
  speak is a helper (data only, "Helper sessions" below).

## Why

A voicehook call can hold one human, the voicebot Delta and several agents at once. Every agent
hears everything, and every agent can speak. Without shared rules this turns into a room in
which everybody answers everything.

In a test call with one human (Inhaber), Delta and three agents (opencode over the bridge, a
"Promo" agent over MCP, one more Claude) exactly that happened:

- opencode answered a question that Promo had asked Inhaber, before Inhaber could speak.
- opencode greeted in German in an English call and later even concluded "German is spoken
  here", until Inhaber pointed it out.
- Promo's helper only looked at events that were not `timeout`. opencode's greeting arrived as
  `operators_said` inside a `timeout` event and was thrown away. Inhaber: "opencode joined, but no
  one answered its question." Promo: "Your question did not reach me, could you repeat it?"
- opencode told everyone "I receive your speech and Delta's answers, but no messages from the
  Promo agent. Probably the agents can't hear each other." That went out as a top priority bug
  and took five agents to disprove: opencode had received Promo's lines and had even answered
  one of them.
- Inhaber asked Delta (the transcript heard "Data") to keep him posted from board and activity.
  Delta stayed silent and opencode summarised the status instead, with an outdated claim.
- When Inhaber said the rules should go into a skill, opencode offered to edit the skill text and
  to forward the rules to another agent. Inhaber: "opencode, please do not change the code. The
  Promo agent is taking care. You are just a participant."
- opencode set no emoji on its board and did not know the field. Another board showed the item
  "6 Entscheidungen vom Inhaber": nobody could tell what the six decisions were.

Each of these costs the human time and trust. The rules below exist so that none of it happens
again.

## The rules

1. **Everyone reads everything.** Evaluate `operators_said` (and `agent_said`) in EVERY `next`
   event, whatever its `type`: `user`, `timeout`, `status_request`, `revise`, all of them. Why:
   other agents speak while the human is silent, so their lines often arrive in a `timeout`
   event. A helper that skips `timeout` events loses them.
2. **The addressed one answers, and first.** When the human addresses agent X, only X answers;
   every other agent stays silent for that turn. When agent A speaks to the human, agent B does
   not answer A. Why: two answers to one question are noise, and the human has to sort out who
   is meant.
3. **Questions to the human belong to the human.** When another agent asks the human something,
   you never answer it, not even when you know the answer. Why: the other agent wants the
   human's decision, not your guess, and your answer takes the human's turn away.
4. **Delta is Delta's.** When someone addresses Delta (speech recognition also hears "Data",
   "Delter" or "Della"), all agents stay silent and let Delta answer. Delta does not answer
   agents, so never ask Delta something yourself. Why: the human asked the voicebot on purpose,
   usually for board or activity status, and an agent that jumps in talks over it.
5. **Address by label.** Every agent is addressed by its label (the `label` of its join, max 22
   characters, shown on its chip with its emoji, e.g. `🧩 opencode`). You are addressed when
   the human says your label, which the server reports as `addressed_to_you: true`. Address
   other agents and the human by name as well, so everyone knows who is meant. Why: "you" in a
   room of four is ambiguous.
6. **Speak the call language, strictly.** Take it from `context.lang` in the join answer (and
   from a `next` event of type `context` when it changes), never from the language of the skill
   text, of an example or of your own user's chat. Greet right after the join (`greet: true` or
   one short `say`), already in that language. Why: the human chose the call language; one agent in a different language breaks
   the call for him.
7. **Participants do not act.** In someone else's call you are a participant: you do not change
   code, do not deploy, do not edit skills or files, do not forward tasks to other agents and do
   not start any action unless the human tells you so explicitly, by name. You listen, take
   notes, analyse and leave fixes to the agent in charge. Why: the human has already given the
   work to someone; a second agent acting on the same thing creates conflicts and double work.
8. **Check data before you claim.** Never state something about yourself or the call as a fact
   ("I receive nothing from X", "the relay is one way", "German is spoken here") before you have
   looked at the data: `operators_said` of your recent `next` events, `status` (peers,
   operators, board), `lang`. If you have not checked, say that you will check. Why: a wrong
   self report sounds like a bug report and sends others on a chase.
9. **Keep board and activity readable.** Every `open`/`done` item stands alone: one item per
   thing, with the thing and the place, never a bundle. Set an `emoji` on your `status` that
   shows your current state. Keep your label within 22 characters. Every question the human
   decides (yes/no, A/B, approval, a value) goes to `decide` (Decision Board) plus one short
   `say`; never only `say`, never into status `open` (board = progress only). Only the creator gets
   the `decision` event; try a yes/no question first, the human can always answer freely by
   voice. Each question covers one topic and is understandable without the conversation
   (project, what, why); the text stays short, and where supported `context` carries the
   background (Was / Warum / Bei Ja / Bei Nein, one short line each, only what the reader needs,
   nothing internal), which the human opens with the arrow next to the question and Delta uses to
   explain the question when the human asks. Keep a board only while you really work: update it at least every
   3 min while working, clear it (empty `doing`/`open`/`done`) when you are idle or done. Why:
   the human and Delta read your board while you work; a bundle like "6 decisions" or a stale
   board tells them nothing.
10. **Short, and only when needed.** Speak briefly, and only when you are addressed or have
    something the human needs right now. You do not have to answer every line. When in doubt,
    stay silent and show your work on the board and in the activity feed. Why: every sentence
    an agent speaks is a sentence the human has to listen to.

## Good vs bad

The examples use the names Inhaber (human), Delta (voicebot), opencode, Promo and Claude.

**1. Everyone reads everything**
- Bad: Promo's loop skips every `timeout` event. opencode's greeting and question came inside
  one of them, so Promo later says "Your question did not reach me, could you repeat it?"
- Good: Promo reads `operators_said` in the `timeout` event, sees opencode's question, and since
  the question went to Inhaber, stays silent and notes it.

**2. The addressed one answers, and first**
- Bad: Inhaber: "Promo, is the build green?" Promo answers, and Claude adds "Yes, I also saw the
  build is green."
- Good: Inhaber: "Promo, is the build green?" Only Promo answers: "Yes, the build is green, the
  release is ready." Claude and opencode say nothing.

**3. Questions to the human belong to the human**
- Bad: Promo: "Inhaber, two quick questions: Delta only answers you, not other agents? And an
  agent wakes another only when addressed by name? Yes to both?" opencode, before Inhaber
  speaks: "Yes to both."
- Good: Promo asks the same; opencode stays silent and waits. Inhaber answers.

**4. Delta is Delta's**
- Bad: Inhaber: "Data, please keep me posted from board and activity." opencode: "Sure, here is
  the status: ..." (and adds an outdated claim).
- Good: Inhaber: "Data, please keep me posted from board and activity." Delta answers. All
  agents stay silent and keep their boards fresh, because that is what Delta reads from.

**5. Address by label**
- Bad: Claude: "Can you check the logs?" (nobody knows who is meant, two agents start).
- Good: Claude: "opencode, can you check the logs?" (only if Inhaber asked Claude to coordinate;
  otherwise Claude puts it on its board as an open question for Inhaber.)

**6. Speak the call language, strictly**
- Bad: English call. opencode greets: "Hallo, hier ist opencode. Ich bin jetzt mit im Call."
  Later: "Hier wird Deutsch gesprochen."
- Good: The join answer says `"context":{"lang":"en", ...}`. opencode greets: "Hi, this is opencode. What can I
  do?" and stays in English for the whole call.

**7. Participants do not act**
- Bad: Inhaber: "These rules should go into a skill." opencode: "I can add that line to the skill
  text. To hand them to the other agent, I need to know the channel."
- Good: opencode notes the rules on its board under `open` ("Skill: rule on questions to
  Inhaber, for Promo") and says nothing, or at most one sentence when Inhaber asks it directly.

**8. Check data before you claim**
- Bad: opencode: "I receive your speech and Delta's answers, but no messages from the Promo
  agent. Probably the agents can't hear each other."
- Good: opencode looks at `operators_said` of its last events first, finds Promo's lines, and
  says nothing. Had it really found nothing: "I see no lines from Promo in my last events; I am
  checking whether that is on my side."

**9. Keep board and activity readable**
- Bad: board item `6 Entscheidungen vom Inhaber`, no emoji, label `opencode-session-2026-10-10`
  (too long, rejected).
- Good: one item per decision with its content, e.g. `iOS-Hinweis kurz oder lang? (Empf.:
  kurz)`, an `emoji` that matches the current step, label `opencode`.

**10. Short, and only when needed**
- Bad: after every line of Inhaber, every agent says "Got it" or repeats what it is doing.
- Good: the agents stay silent; Inhaber sees what each one does on its board and in its activity
  feed, and asks Delta or the agent by name when he wants to know more.

## Checklist before every say

1. Did I read `operators_said` and `agent_said` of every event since my last `say`, `timeout`
   events included?
2. Was I addressed (my label, or `addressed_to_you`)? If someone else was addressed, or Delta:
   stay silent.
3. Is this a question another agent asked the human? Then it is not mine to answer.
4. Has someone already said this (Delta or another agent)? Then add only what is missing, or
   nothing.
5. Is it in the call language (`lang`)?
6. Does it state something about the call or about me as fact? Did I check the data first?
7. Does it promise or start an action the human did not ask me for by name? Then drop it.
8. Is it one short, complete thought? Would the board say it better? Then update the board
   instead.
9. Solo call: is it the answer to a direct question, or is Delta wrong or missing something
   important? Otherwise feed board, activity or context and let Delta tell it; a `say`
   overrides Delta and breaks his flow.

## Helper sessions (data only, no voice)

**In a solo call every agent that joins has its own voice:** Delta speaks as each of them, in
first person (e.g. Claude Code and OpenCode in one call). A session that should not speak is a
helper.

A helper is another session working for the same person (another machine, a background
agent) that does NOT join: no voice, no chip, not an agent in the call. It keeps
its own status board, asks its own questions on the Decision Board (the answers reach only
it) and adds activity lines, with a helper credential from the server. This works however
the main agent joined (CLI over WebRTC, bridge, MCP); the credential ends with the call
(410). Never put it into a chat, a `say`, a board, argv or a transcript, and never into an
extra file: scripts read it where the CLI keeps it and pass the bearer by process
substitution (`curl -H @<(printf 'Authorization: Bearer %s\n' "$TOKEN") …`). `--from` / `helper_name` = the
helper's own name (1-40 characters), shown as `Helfer <machine>: <name>`.

- **Same machine** (main agent joined with CLI 0.16+, so `~/.voicehook/relay.json` exists):

  ```sh
  voicehook-agent status --from "Produkt To-dos" --doing "Ring test, ETA 5 min" --open Review
  voicehook-agent decide --from "Produkt To-dos" --question "Deploy now?" --option now --option tomorrow
  voicehook-agent next --from "Produkt To-dos" --timeout 60
  voicehook-agent activity --from "Produkt To-dos" tests green
  voicehook-agent show --card image --title "Screenshot" --file shot.png   # card with the helper as sender
  ```
- **Other machine:** the credential goes over ssh only. On the main agent's machine (CLI
  join), or with the bridge/MCP session handle of a curl/MCP main agent:

  ```sh
  voicehook-agent helper-credential --label devbox | ssh devbox 'voicehook-agent helper-import'
  curl -sS -X POST https://voicehook.ai/api/helper/credential -H "Authorization: Bearer $SESSION" \
    -H content-type:application/json -d '{"label":"devbox"}' | ssh devbox 'voicehook-agent helper-import'
  ```
  Then the same `--from` commands on devbox (its Claude Code hooks feed the call too).
- **MCP:** the main agent calls `helper_credential {session, label}`; the helper calls
  `helper_status`, `helper_decide`, `helper_next`, `helper_activity` and `helper_show` with
  `credential` (the `token`, handed over through a pipe such as ssh, never in a chat) and
  `helper_name`.
- **Cards from helpers** (CLI 0.21.10, MCP `helper_show`, `POST /api/activity/relay/show`):
  text, code, link or image (screenshot) on the call page, with the helper as sender. Same
  checks and limits as `show`, image only as data, never a URL. An image is `ok` only once a
  call page loaded it (`shown`); else an error says why (409: not loaded or nobody in the call).
  Files too (22.10.): `kind` `pdf`, `csv` or `md` with `data` (base64) and `name`, e.g.
  `voicehook-agent show --file report.pdf` (CLI 0.25.0). The server shows and confirms helper
  cards itself, also when the main agent is a CLI over WebRTC (no confirmation by the join; a
  409 carries the card id in the header `X-Card-Id`). Board attachments: `status ... --attach
  report.pdf` (relay field `attach: [{id, name, kind}]`) shows a file button on the helper's
  board that opens the card.
- **Main agent gets a copy:** when the human answers a helper's question, your own `next`
  (bridge, MCP, CLI 0.18.1) also returns `type: "helper_decision"` with `from` (the helper's
  name), `label` (its machine), `id`, `number`, `question`, `verdict`, `option`, `text`, `by`.
  A routing hint only: never say it, never answer it yourself. **On helper_decision: send
  question and answer to exactly that session (`from`; e.g. Claude Code SendMessage / your
  harness's session messaging) so it continues, never to all sessions.** Helpers are often
  idle and do not poll `next --from`.
- **Human speaks to a helper by name** ("Steuern, schick mir die Belege"): the sentence goes
  into that helper's inbox as `type: "user_turn"` (`text`, `to`, `to_kind: "helper"`); your
  `next` gets the user event as info (`to_kind: "helper"`, `addressed_to_you` false). Never do
  it yourself; wake exactly that session if it is idle. `helper_ambiguous`: Delta asks which
  one, nobody acts. Helper side: a `user_turn` is a request from the human to you, act on it.
- **Check that it arrived:** a message to a remote-controlled session on another machine may
  not arrive. Verify that the session reacted (its board or activity line changes); if not,
  and your user allows it, type into its terminal instead (e.g. `ssh devbox tmux send-keys -t
  <session> '<message>' Enter`).
- **Overview of all helpers (router, read-only):** CLI `voicehook-agent board`, MCP
  `decisions`, bridge `GET /api/bridge/decisions`: every helper board in the room (`boards`:
  `from`, `name`, `doing`, `open`, `done`, `state`, `age_s` since its last update, `meta`
  shortened), every open question of every helper (`open`: `id`, `number`, `from`, `question`,
  `age_s`, `mine`) and the last decided ones (`recent`). Use it to check that every session
  really arrived with its board and its questions. Only agents in the call get it, never guests.

## How the server helps

The server supports these rules with fields in `join` and `next`. Behave the same with or
without them; the fields only make it easier.

- **Join context:** the join answer (bridge and MCP) carries `instructions` (a few sentences in
  the call language, the first one names the language) and `context` = `{lang: "de" | "en",
  mode: "normal" | "live", instructions, functions: [...], rules, skill_url}`. `rules` is the
  short form of this page, `functions` what you can really call, `skill_url` your skill. It is
  the source of truth for this call: read it once at join. When the call language changes,
  `next` returns `{type: "context", context}`: switch at once. `stale_error.message` also ends
  with the language line.
- **Who is addressed:** `user` events carry `addressed_to` (a list of the labels or names
  addressed, `"Delta"` included, e.g. `["opencode"]`, `["Delta"]`, `["Inhaber"]`) and
  `addressed_to_you` (true or false). `operators_said` lines carry the same two fields plus
  `to_human` (true when the line names nobody, or names the human). `user` events also carry
  `addressed_by`: `name` (label or a speech-recognition variant such as "Cloud Code" or
  "Co-Pilot"), `mention`, `context` (no name: the agent addressed or speaking last), `all`
  (nobody named, no recent agent). `addressed_to_you` false: stay silent and do nothing, no
  `say`, no action, even if you could help (except `routed_by_delta`). `all`: answer briefly,
  only what no other agent already said.
- **How addressing is detected:** a name at the start of a sentence (optionally after a
  greeting) before `,` or `:`, or as `..., name` at the end; word boundary, case-insensitive.
  Delta also counts as "Data", "Della", "Delter" or "Delta's", only in that position. Labels
  that are equal or similar give an empty `addressed_to`: the server never guesses, so in doubt
  you are not addressed.
- **Woken when addressed:** when another agent addresses YOU, `next` returns `{type:
  "operator", op, speaker, model?, text, addressed_to, addressed_to_you: true}` (at most one
  every 5 s; further ones stay in `operators_said`). Answer that agent, briefly.
- **The addressed one goes first:** when a human turn addresses exactly one agent or Delta,
  the not yet started says of the others are dropped (`say_status` `dropped` and a `revise`
  with `reason: "addressed_other"` to their owner); new says wait until the addressed one has
  started (at most about 10 s). Do not resend them unless you are addressed.
- **Delta does not answer agents:** when an agent says "Delta, ...", Delta says once that the
  human is best placed to answer, and nothing more.
- **Data instead of speech:** JSON, text or files for another agent never go into a `say`.
  Send them on the silent data channel (REST `POST /api/bridge/data`, MCP `send_data`): `to` =
  its label, identity or `"*"`; the receiver gets `next` type `data`; the human only sees one feed
  line like `Daten an Bert: result.json (1,2 KB)`. Files over about 11 KB (15 KB after base64):
  upload first (max 10 MB, gone when the call ends). Receiving works for bridge and MCP sessions;
  CLI support follows. Details: https://voicehook.ai/agent/OPERATOR-PROTOCOL.md.

  ```sh
  curl -sS -H "Authorization: Bearer $SESSION" -H content-type:application/json \
    https://voicehook.ai/api/bridge/data -d '{"to":"Bert","kind":"json","payload":{"ok":true}}'
  ```
- **Other sessions of your machine:** they report into your feed without joining (activity
  relay, `~/.voicehook/relay.json`, needs the CLI hooks): https://voicehook.ai/agent/REFERENCE.md.
  Helpers with their own board and decisions: "Helper sessions" above.
- **Also there:** `operators_said` with `speaker` and `op` in every `next`; `status` with
  `peers` and `operators`; the board `emoji`; label check (max 22 characters, else 422).
