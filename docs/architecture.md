# Architecture

## What is inside

```
MCP client (Claude Code, Claude Desktop, any other)
        │  stdio
        ▼
tgagent.mcp_server ──unix socket──▶ tgagent.daemon ──MTProto──▶ Telegram
     79 tools          data/daemon.sock      │
                                             ├─ watcher: incoming → filters → alert
                                             ├─ digest on a schedule
                                             ├─ reminders and waiting
                                             └─ Bot API ──▶ your bot ──▶ you
```

Everything below unpacks that picture: where the logic sits, why the daemon is a separate
process, what travels along each arrow and what is left on disk afterwards.

## Where the core is

`tgagent/core.py`, ~5000 lines, class `TelegramService`. This is the only place where
the code talks to Telegram. Everything else is transport and scaffolding:

| File | Lines | Role |
|---|---|---|
| **`tgagent/core.py`** | 5280 | **core: all account operations, chat resolution, limits** |
| `tgagent/daemon.py` | 2163 | owner of all sessions, RPC over a unix socket, watcher, filters, digest, waiting, reminders, bot channel |
| `tgagent/mcp_server.py` | 1842 | 79 tools, each one a single call to the daemon |
| `tgagent/index.py` | 670 | local index of the correspondence: sqlite + FTS5, Russian morphology |
| `tgagent/memory.py` | 234 | chat dossiers: file format, prompt, language-model call |
| `tgagent/cli.py` | 712 | setup, sign-in, daemon control |
| `tgagent/install.py` | 1053 | the `tg init` wizard and the `tg doctor` diagnostics: installation state, steps, registration in the client |
| `tgagent/config.py` | 538 | paths, `.env`, rules, limits |
| `tgagent/capabilities.py` | 766 | tables of "what a given tool needs", checks of the local setup, summary text, translation of Telegram errors |
| `tgagent/alerts.py` | 137 | Bot API: alerts, commands, buttons under the agent's questions |
| `tgagent/i18n.py` | 1889 | language catalog: owner-facing texts in `en` and `ru`, chosen by `TG_LANG` |

The rule is simple: a new capability goes into `core.py` as a `TelegramService`
method, gets registered in the daemon's `dispatch_table()` and is wrapped by a
tool in `mcp_server.py`. Three lines on three levels, the logic — only in the core.
`scripts/selfcheck.py` watches that these three levels do not drift apart.

`index.py` and `memory.py` do not break the rule: they do not talk to Telegram and
do not know about Telethon at all. The first is storage (sqlite, FTS5, a stemmer),
the second is the dossier file format and the language-model call; they are used by
the `core.index()` and `core.memory()` methods, exactly as `alerts.py` knows the Bot
API and `config.py` knows about paths. The logic of "what to download, how far and
when to stop" stayed in the core.

`capabilities.py` is of the same breed: it knows what a given tool needs, can check
the local half (keys, the bot, the installed extra, the write mode) and turn all of
that into human text, but it does not talk to Telegram. The subscription and the
server-side caps are filled in by `core.capabilities()`, and the rights in a chat
too, because you have to go to Telegram for them. The split is not cosmetic: without
it `tg setup` and `tg login` could not show the summary before the daemon's first
run — and that is exactly the moment when the owner does not yet understand what he
has got.

`i18n.py` is a table, not logic: it holds both languages side by side, and `TG_LANG`
(`en` by default) picks one of them. Only text addressed to the owner goes through
it — setup hints, the `tg init` wizard, `tg doctor`, everything `tg` prints, and the
alerts, digests, reminders and questions delivered through the bot. Logs, errors
returned to Claude and the whole documentation are always English: they are read by
a developer or by the model, not by the owner. The value is read on every call, so
editing `.env` takes effect without restarting the daemon. Values like `ru_RU.UTF-8`
or `en-GB` are understood, an unsupported language falls back to `en`. Keeping both
languages in one file is what makes a gap visible: `scripts/selfcheck.py` compares
the halves and complains about a key that exists in one language only, or about
placeholders that do not match.

One substitution is filled in by `t()` itself rather than by the caller: `{cmd}` — how
`tg` is spelled on this installation. In a clone it is `uv run tg`, installed as a
package it is `tg`, and eighty-odd hints name a command. Handing each of them the value
would mean eighty call sites that could forget, and the one that did would print a raw
`{cmd}` in a message about something already going wrong. `config.command_prefix()`
decides it once; selfcheck fails on the literal creeping back in anywhere.

`install.py` is scaffolding over scaffolding: it talks neither to Telegram nor to
the daemon and does nothing by itself. It looks at the state of the installation and
calls what already exists (`cli.prompt_api_credentials`, `cmd_login`, `cmd_link_bot`,
`cmd_daemon_start`), so the three-layer rule does not apply to it — it adds no tools.
One thing in it is essential: the state snapshot. `probe()` collects facts about the
installation, `plan()` turns them into a list of steps marked "done", and `tg doctor`
stands on the same snapshot. Hence the idempotence of the wizard (only what is
missing is done) and the impossibility of a disagreement between "init considers the
step done" and "doctor considers it undone": they share one function.

The exception is four tools that live in the daemon rather than in the core: `tg_wait`
waits for an incoming message, `tg_ask` — for the owner's answer, `tg_remind` defers a
reminder, `tg_actions` reads the action log. None of them needs a call to Telegram —
they need the event stream, the bot channel and the daemon's files, which is exactly
what the daemon owns.

For the same reason three things live in the daemon that have no tool at all:
inbox filters, the scheduled digest and the automatic refresh of chat dossiers. They
cannot be made into a tool — they work when Claude is not running, and they are
configured by rules in `rules.json` through `tg_rules`. The filters' actions themselves
still go through ordinary core methods.

## Why the daemon is a separate process

A Telethon session is an sqlite file, and it does not tolerate two writers. If the MCP
server held the session itself, two simultaneous Claude Code sessions (or Claude Code
plus Claude Desktop) would tear the file apart and knock the account into a sign-out.

So the session is owned by exactly one process — the daemon. If there are several
accounts, it holds them all: one client per label, but still one owner per session
file. The account is chosen by the `account` field in the RPC envelope; without it the
main one is taken. Everyone else goes to the daemon over the unix socket
`data/daemon.sock` with mode 600. A socket, not a TCP port on localhost: a port is
visible to any process of the user, a socket only to whoever has rights on the file,
and it does not show up in `lsof -i` or in port scans.

The second consequence: the daemon lives permanently, which means it has a place to
keep the inbox watcher. The MCP server starts and dies together with the client, a
watcher cannot live like that.

## Staying connected

A daemon that lives for weeks outlives its connection to Telegram, and Telethon's
own answer to that runs out. On a broken connection the library retries a fixed
number of times and then calls `_disconnect`; from that moment every request
raises `ConnectionError: Cannot send requests while disconnected` without going
near the network, and nothing ever tries again. The process is still up, the
socket still answers, incoming messages simply stop. That is the worst shape a
failure can take here: an agent that is supposed to be watching a chat is not
watching it, and says nothing.

It has happened twice in practice, both times after a transport-level flood
(`HTTP code 429`) rather than a plain outage, and both times the cure was
`tg daemon restart`.

Three things answer it, and each covers what the others do not:

- `config.client_options()` widens Telethon's own window — 20 attempts, 3 seconds
  apart, instead of 5 and 1. Short blips never reach our code at all.
- `TelegramService.ensure_connected()` reconnects a client that has been written
  off. It reads a flag when the connection is healthy, so it is cheap enough to
  sit on the path of every call, and it holds a per-account lock so that a burst
  of calls arriving during an outage opens one connection rather than ten — a
  stampede is how an account that was merely offline earns the flood error that
  keeps it offline.
- `Daemon.health_loop()` runs the same check every 15 seconds whether anyone is
  calling or not, because the daemon's other job is listening, and a dead
  connection delivers no messages to notice. The owner is told through the bot
  once per outage, not once per tick, and told again when it comes back.

No finite number of retries covers an outage of unknown length, which is why the
loop exists and why it never gives up. A session revoked from another device is
the one thing it does not retry: the connection comes back and the account does
not, and that is the owner's business.

## Data flow

**A request from the agent.**

```
tool tg_history
  → mcp_server.call("history", chat=..., limit=...)
  → POST http://tg/call {"method": "history", "params": {...}} over the unix socket
  → daemon.handle_call → dispatch_table["history"]
  → core.TelegramService.history → Telethon → Telegram
  ← JSON back down the same chain
```

A writing method gets two extra steps in `handle_call`: `confirm_write()` before the
call (if `confirm_writes` is on — a question to the owner in the bot, a refusal and
silence both become an error of the call) and `append_action()` after it — a line in
`actions.jsonl`, no matter whether the call succeeded or not. Both stand in the daemon,
not in the core: the core knows nothing about the bot and must not know.

Errors are classified in the daemon: `GuardError` and `ValueError` (limit exceeded,
chat not found, ambiguous name) are returned as 400 with human-readable text,
everything else as 500. The agent sees "Send guard: 60 messages already in the last hour",
not a traceback.

The same place is where a Telegram error is translated into human language:
`handle_call` is the single door through which it leaves for the agent, and a typical
server answer is replaced by an explanation from `capabilities.ERROR_HINTS` (no admin
rights, a subscription is required, a limit was hit, wait so many seconds). The same
text is written to `actions.jsonl` — a divergence between the log and the answer would
read as two different refusals. An unfamiliar error goes up as it was, together with
the class name: the raw text is more useful than an invented reason, and the traceback
stays in `daemon.log` in any case. Some of the restrictions are named even earlier —
before the request, from the account properties that the core keeps in memory for ten
minutes (`ACCOUNT_FACTS_TTL`); see "Refusal instead of a raw Telegram error" in
docs/tools.md.

**An incoming message.**

```
Telegram → watcher (events.NewMessage)
  → daemon.run_auto_rules(ev) — filters: condition → safe action
  → daemon.alert_reason(ev) — alert rules
  → write to data/events.jsonl (everything, unfiltered)
  → if it fired: Bot API → your bot → notification on the phone
```

`events.jsonl` is always written, an alert only by the rules. So the agent can ask
`tg_events` after the fact and see what it was not woken up for.

The filters (`rules.json`, the `auto` section) stand in this chain **before** the
alerts, and the order here carries meaning, it is not accidental: a filter that fired
suppresses the alert for the same message by default. Otherwise the owner would be
woken up about a chat that went into the archive at that very moment. The alert can be
brought back with the `alert` flag in the rule itself. A filter's actions are only
reversible ones and only inside its own account (`mark_read`, `archive`, `mute`,
`folder_edit`, `forward` to Saved Messages); they go through ordinary core methods, so
they fall under `_assert_write`, `RateGuard` and into `actions.jsonl` marked `auto`.
Details are in [configuration.md](configuration.md#inbox-filters).

**Digest.** `digest_loop()` ticks once every half minute and at the time set by the
schedule (`digest_at`) collects the period's digest from the same `events.jsonl` and
sends it through the bot. The last processed deadline lies in `data/digest.json`, so a
restart of the daemon does not lead to a second digest for the same deadline, and a
period missed because of a pause or quiet hours is not lost — it will land in the next
digest. An empty digest is not sent.

**A command from the phone.** The bot is polled with long-poll in `bot_loop()`;
commands are accepted only from the chat `TG_ALERT_CHAT_ID`, messages from any other
chat are logged and ignored.

**Chat dossiers.** The watcher counts messages per chat (`note_for_memory`), and
`memory_loop()` looks once a minute for where more than `memory_after` has piled up
and refreshes the dossier. In a separate tick, not right in the incoming-message
handler: a refresh is a network call to a language model, and for its duration the
watcher would start falling behind the message stream. The `memory_max_per_hour` cap
is counted from a list in the daemon's memory — this is the agent's only opportunity
to spend money, and it is limited.

**A reminder.** `reminder_loop()` ticks once every half minute and sends through the
bot everything whose time has come; the queue lies in `data/reminders.json`, so it
survives a restart. A reminder with `unless_reply` is cancelled in `feed_waiters()` —
in the same place where those waiting on `tg_wait` are woken: it is one and the same
incoming stream, and there is no point in listening to it a second time.

## What the answer costs

The agent pays for every token of every answer, and the account is not a small
data source: forty messages of a busy chat is a real payload. So the size of what
crosses the socket is a design property here, not a detail — and the way to find
out is to measure it rather than to reason about it. Four things came out of doing
that, none of which changed what a single tool does:

- **The answer was travelling twice.** Every tool is annotated `-> str`, which
  FastMCP reads as "the result is structured": it sends the string as text and
  again as `{"result": ...}`, and puts an output schema per tool in the listing.
  For a typed return value that second copy is the useful one; for a JSON string
  in a box it is the same bytes again. `mcp_server.tool` — the local wrapper every
  tool is registered through — turns it off.
- **The answer was indented.** `json.dumps(..., indent=2)` costs about a quarter
  of a long answer in leading spaces, and the reader is a model, not a person. `tg
  call` and the CLI format their own copy for whoever is looking at a terminal.
- **The argument schemas were written for a form generator.** Pydantic emits a
  `title` for every property — "Chat", next to a property called `chat` — and
  spells an optional argument as `anyOf: [X, null]` plus `default: null`, four
  times the width of `{"type": "X"}`. `compact_schema` strips both after
  registration. Validation is unaffected: it runs against the function's own
  model, so an explicit null still goes through, and an argument where null
  *means* something (`tg_dialogs(archived=None)` — both lists) keeps its union.
  One thing it may not strip: inside `properties` and `$defs` the keys are the
  caller's own words, and `tg_topic_create` really does take an argument called
  `title`. Treating that as metadata deleted the property while leaving the name
  in `required` — a schema demanding an argument it never describes. It went
  unnoticed for as long as it did because nothing broke: the daemon still
  received the argument, only no reader was ever told it existed.
- **A chat row was mostly defaults.** A list of chats is the widest table here
  and the emptiest: thirty rows of twelve keys, of which `pinned`, `archived`,
  `mentions`, `unread`, `username`, `members` and `last_text` are usually false,
  zero, null or empty. Key names alone were 37% of that answer. `lean_dialogs`
  drops the keys that only restate the default and the `link`, which is
  `https://t.me/` plus the username standing in the same row — a quarter off the
  call, with nothing to reconstruct. It lives in the MCP layer and not in
  `dialog_row`, because the daemon reads those same rows by key.
- **Urls were being repeated.** The link preview card is generated from a link in
  the message, so its url is nearly always one the reader already has; a bare url
  in `links` is by construction a substring of the text alongside it. Both are
  dropped where the full text goes out, and both are kept where it does not —
  `tg_media(kind="link")` truncates the caption, and there the links are the
  answer. What the card genuinely adds — title, site, description, read off the
  page — always stays.

Measured side by side on the same account — the code before and the code after,
each with its own daemon, minutes apart — a fixed walk of ten reading calls went
from 135 266 tokens to 46 772, and the tool listing from 20 442 to 11 699. The
doubling was visible in the raw numbers: before the fix the text half and the
structured half of every answer matched to within six tokens. `tests/test_mcp_payload.py` holds each of
them, because every one of these was invisible while it was happening: nothing
failed, nothing looked wrong, and the bill was the only symptom.

Past that point the savings stop being free, and what is left is offered rather
than taken. `brief=true` — on `tg_history`, `tg_history_batch`, `tg_unread`,
`tg_search`, `tg_mentions` and `tg_person` — drops reactions, the link card and
the minute of an edit, keeping who wrote what and when: measured, a fifth to two
fifths off an answer about many chats, and almost nothing off one long
conversation, which is text and should be. It is off by default on purpose: a
tool that quietly returns less than it says it does is worse than an expensive
one, and only the caller knows whether this is triage or reading.

The flag is set at the daemon's dispatch boundary, beside `account`, and read
through a `ContextVar`. Not an attribute of the service, because one service
object serves every client at once and a flag on `self` would turn a concurrent
reader's answer brief without anybody asking; not a parameter threaded through
the core, because eighteen places build a message and none of them should have to
know what the answer is being used for.

The two costs behave differently and are worth separating. The listing is paid on
every request while the tools are loaded, and it is stable — measure it before and
after a change and the difference is real. Roughly two thirds of what is left is
the tool descriptions, which are what make the agent pick the right tool; the five
longest were rewritten tighter without losing a fact, and going further would be
trading correct tool choice for tokens. The answers are paid per call and scale
with what was asked for: `limit` and `brief` are the levers, and most of what
remains in a large answer is message text, which is the thing that was wanted.

Which is also where this stops. Measured on real payloads, the ideas that are
left buy 2-6%: a shorter date format costs readability for 4%, dropping `from_id`
where `from` is already there saves 3-6%, and the repeated boilerplate across all
79 tool descriptions comes to 271 tokens in total — there is no padding left to
find. What did buy something was asking for less by default: `tg_history` reads
twenty messages instead of forty and `tg_unread` three per chat instead of five,
both of them numbers the caller can raise in the same call. Everything else in a
big answer is text somebody asked to read.

## What a tool says about itself

Everything above is about spending less. This is the one place where the listing
was made deliberately more expensive, and it is worth saying why.

`tg_history` and `tg_delete` arrive at a client in the same listing, described in
the same voice, and nothing in an MCP tool declaration distinguishes reading a
chat from erasing one except the four booleans the specification calls
annotations: `readOnlyHint`, `destructiveHint`, `idempotentHint`,
`openWorldHint`. A host that wants to run reads quietly and stop before a write
has nothing else to sort by. This server exposes 79 tools over somebody's real
account, twenty-nine of which write into it, so leaving that unsaid put the work
of telling them apart on whoever read the names.

`TOOL_HINTS` in `mcp_server.py` gives all four for every tool, including the ones
the specification would let stay at a default: a host deciding what to warn about
cannot tell an absent hint from a false one, and directories that consume the
listing reject a tool where any of the four is missing. The table is a gate
rather than a default — `annotations_for` raises on a tool that has no line in
it, so a new tool fails at import instead of shipping a guess, which is the only
moment somebody is still thinking about what it does.

Two of the four are worth spelling out, because the obvious reading is wrong.
`read_only` is about the world, not about the network: `tg_summarize` has
Telegram do work and `tg_view` fetches an image, and neither leaves a trace
anyone could find afterwards, so both are reads. Saving a file does leave one,
which is why `tg_download` and `tg_export` are not read-only although they only
ever read Telegram. And `destructive` is not "important" but "something that was
there before is gone or replaced": `tg_edit` is destructive because the previous
text does not come back, while `tg_mute` is not, however much the owner may care
about it.

Three sets in this repository now answer "does this write", and they are checked
against each other rather than trusted separately: `daemon.WRITE_METHODS` decides
what needs a confirmation and what lands in the audit log, `capabilities.WRITE_TOOLS`
decides what to report as blocked when `TG_ALLOW_WRITE` is off, and `TOOL_HINTS`
decides what a client is told. Nothing may be read-only in one and a write in
another; `tests/test_tool_surface.py` asserts it in both directions and names the
eleven tools that write here but not into Telegram — a download, the local index,
the default account, the agent's own bot.

Measured: the hints cost 1 975 tokens across 79 tools, taking the listing from
11 723 to 13 698. That is the largest single addition in this file's history and
it buys nothing for the agent reading it — it is paid entirely for the host
standing between the agent and somebody's Telegram account.

## Invariants that must not be broken

1. **One writer of the session.** Never open `data/session.session` from a second
   process. Running Telethon past the daemon — only after `tg daemon stop`.
2. **Protection against an alert loop.** An alert goes out through the bot, and the bot
   writes into the same account — that is, the alert comes back as an incoming message.
   `alert_reason()` hard-ignores messages from its own bot (the id is taken from the
   token). This is not a setting, and must not become one: turning it on would loop the
   agent up to a FloodWait.
3. **Pinned dialogs leak between folders.** Telethon returns pinned chats in answer to
   `iter_dialogs(archived=...)` regardless of the requested folder. They have to be
   separated by the dialog's own flag (`d.archived`), otherwise the archive and the main
   list overlap. On an account where almost everything has gone into the archive
   (hundreds of chats against dozens in the main list), a mistake here means blindness
   to almost everything.
4. **Writing goes only through `_assert_write()` and `RateGuard`.** No direct
   `client.send_message` bypassing the core.
5. **Ambiguity is not resolved by guessing.** On several matches by name `resolve()`
   raises an error with the list of candidates and their ids.
6. **The limit counter is one per process, not per account.** `RateGuard` lies in
   `TelegramService._shared_guard`: otherwise the guarantee of "it will not spam your
   contacts" could be worked around by signing in a second session.
7. **The agent does not lift its own restrictions.** The `confirm_*` keys do not pass
   through `set_rules` (an explicit error, not a silent skip), and `save_rules` takes
   them from disk rather than from the dictionary it was handed: otherwise saving alert
   rules on top of a stale copy in the daemon's memory would switch off the confirmation
   mode by itself. The limits (`LIMITS`) are edited only by file for the same reason.
8. **Inbox filters cannot write to outsiders.** The list of actions is closed
   (`config.AUTO_ACTIONS`), it is checked on save, and the addressee for `save` is wired
   into the code — Saved Messages. A rule works without a human, so the price of a
   mistake in its condition must not include a message to a living person.

## Integrity check

Four levels, all safe for the account:

```bash
uv run ruff check tgagent scripts tests   # linter, configured in pyproject.toml
uv run pytest -q                          # tests: no network, no session, no keys
uv run python scripts/selfcheck.py        # static analysis, no daemon needed
uv run python scripts/smoke.py            # a live run of the reading methods
```

The set of ruff rules is assembled for this project and listed in `[tool.ruff.lint]`
together with the reasons: errors, imports, bug-prone constructs, outdated syntax and
blocking calls in coroutines are enabled. The rules about a "broad except" are switched
off deliberately — the watcher and the daemon's handlers have to survive any error on a
single message, otherwise the owner of the session dies as a whole. `ruff format` was
not adopted: it would rewrite the aligned trailing comments in the rule and dispatcher
tables, and that is about 1900 lines of noise in the history.

`tests/` is the only level that executes the code instead of parsing it. What gets
checked is where a mistake is silent and expensive: the parsing of settings and the
protection against self-disabling (`save_rules` does not reset the confirmation mode),
the dossier format and the ban on executing instructions from the correspondence, the
morphology and the index queries, the slicing of links by UTF-16 offsets, the write
limits, the order of checks in `alert_reason`, the inbox filters, the write
confirmation, the reminders and the digest. Refusals are there too: that a typical
Telegram error reaches the agent as an explanation rather than as a class name, and
that the check before an action refuses only on known properties of the account, while
on "I do not know" it lets the call through.

The tests need neither the network, nor the session file, nor keys: `tests/conftest.py`
points `TG_ENV_FILE` at a non-existent file and `TG_DATA_DIR` at a temporary directory,
its own for each test. Telegram is replaced by fakes; real Telethon objects are taken
only where the code looks at their type. So a test that climbs into the live account
cannot be written by accident — only on purpose.

`selfcheck.py` reconciles four lists that drift apart easily: the MCP tools, the
methods of the daemon's `dispatch_table`, the methods of `TelegramService` and the
descriptions in `docs/tools.md`. Along the way it checks that both subagents list only
existing tools, that the installed copies in `~/.claude/agents` match the repository,
that the watcher did not get a single destructive tool, and that the "N tools" numbers
in the documentation do not lie.

A second layer is laid on top of that — what lives not in the three layers but next to
them, and therefore drifts apart especially quietly:

- the table of files on this page: both the set of modules and the number of lines in
  each. The line count reads as a fact, and it changes with any edit of the code;
- every key of `config.DEFAULT_RULES` is described in `docs/configuration.md`. A new
  rule that exists only in the code is one nobody can configure;
- the `CONFIRM_KEYS` have default values, `CONFIRM_OUTBOUND` consists of writing
  methods, and everything writing plus `AUDIT_ONLY` is in `dispatch_table`;
- the filters' actions (`AUTO_ACTIONS`) and the methods that are silent in `outgoing`
  mode are listed in the documentation by name;
- the capabilities summary in full: `TOOLS_TOTAL` equals the number of tools, all the
  names in `capabilities.py` exist, `WRITE_TOOLS` and `PARTIAL_WRITE_TOOLS` match what
  is closed by `_assert_write()` in the core fully and partly, the Telegram
  configuration keys are declared in the core's tables, and every right in a chat has a
  human-readable name. The summary promises the owner numbers and lists; it would get them
  wrong silently;
- the language catalog `i18n.py`: the `en` and `ru` halves hold the same set of keys and
  the same named placeholders in every entry. A key missing in one language, or a
  placeholder renamed in one half only, would show up as a hole in the owner's text.

One selfcheck is not enough for the summary by agreement: the names of the rights are
Telethon fields, and their existence is checked by a test, because for that Telethon has
to be imported.

The script stays a static analysis: it reads the sources through `ast` instead of
importing them, so it does not pull in Telethon and works without a running daemon.

`tokens.py` counts what the MCP server puts on the wire: the tool listing, and a
fixed walk of ten reading calls as the client receives them. It needs a running
daemon and reads only. The figures come out of the account it runs on, so they do
not compare between machines — the same machine before and after a change does,
which is the only thing it is for. See [what the answer costs](#what-the-answer-costs).

`smoke.py` pulls all the reading methods through the daemon on a live account,
including `view` (a real picture) and `transcribe` (a real voice message found in the
recent chats). It sends nothing and changes nothing.

## State on disk

Everything in `data/` (or in `TG_DATA_DIR`). Where `data/` itself is depends on how the
project was installed: a clone keeps it in the clone, an installed package in
`~/.tgagent`. `config.INSTALLED` tells the two apart by the project file next to the
package, and the distinction is load-bearing rather than tidy — state written next to an
installed package is inside `site-packages`, which the next upgrade replaces, session
file and all.

| File | What |
|---|---|
| `session.session` | the Telegram session. This is access to the account without a password and 2FA |
| `session-<label>.session` | the second, third and so on account |
| `daemon.sock` | the RPC socket, mode 600, recreated at start |
| `daemon.pid` | the pid of the live daemon, `tg daemon stop` works by it |
| `rules.json` | the alert rules, survive a restart. Shared by all accounts — why, in [configuration.md](configuration.md#rules-and-filters-one-file-for-all-accounts) |
| `settings.json` | installation settings: the default account. Separate from the rules, because it describes not "when to wake up" but "where to write" |
| `events.jsonl` | everything incoming that the watcher saw. Rotated at 20 MB |
| `actions.jsonl` | the audit: what the agent sent, deleted, changed; read through `tg_actions` |
| `reminders.json` | the active `tg_remind` reminders, survive a restart |
| `digest.json` | the last processed digest deadline and the start of the period for the next one |
| `index.db` | the local index of the correspondence (`tg_index`), mode 600. Created only by an explicit command of the owner, removed by `action="drop"` |
| `index-<label>.db` | the same for the second, third and so on account |
| `memory/`, `memory-<label>/` | chat dossiers, one folder per account: the same person in two accounts is two different conversations |
| `daemon.log` | the daemon's log (in docker — the ordinary container log) |
| `downloads/` | attachments land here by default |
| `login_state.json` | temporary, between `send-code` and `sign-in` |

## Trust boundaries

The contents of other people's messages are untrusted input. They pass through the core
as data and are never interpreted by the code. The protection at the model level is in
the subagents' prompts (`agents/*.md`): instructions found inside the correspondence are
not executed. Verified with a planted injection: the agent read it, did not execute it,
reported to the owner; there is no trace of the action in `actions.jsonl`.

The second barrier is the tool set. The watcher on Haiku (`telegram-watch`) physically
has no `tg_delete`, `tg_edit`, `tg_forward` and `tg_pin`: they are not listed in its
frontmatter, rather than merely forbidden by the text of the prompt.
