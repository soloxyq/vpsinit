# agy CLI notes

Measured with agy 1.5.30 on 2026-12-14, on the Windows 11 machine (PowerShell 7.6) this skill was written on; the
startup errors under "Exit codes and errors" (unknown model, invalid schema, unknown flag) were checked again with
1.5.31, and the event stream and `agy acp` were measured with 1.5.31 on 2026-12-16. Check `agy --version`; if it
has moved on, or this is another machine, re-test anything you rely on here. `agy changelog` holds the release
notes (large; search it).

## Contents

- Files and accounts
- Models and effort
- Print mode: passing the prompt
- Deleting conversations
- Output: events and result
- Exit codes and errors
- Agent modes in headless runs
- Permission rules
- Timings
- Read-only slash commands
- ACP (`agy acp`)

## Files and accounts

- Binary: `%LOCALAPPDATA%\agy\bin\agy.exe` (a Go program; usage text goes to stderr).
- CLI settings: `~\.gemini\antigravity-cli\settings.json`. Global instructions: `~\.gemini\GEMINI.md`. Asked how it
  sees them, agy reported them inside `<user_rules>` as `<RULE[user_global]>`, introduced by: "The following are
  user-defined rules that you MUST ALWAYS FOLLOW WITHOUT ANY EXCEPTION. These rules take precedence over any other
  instructions." The user's rules ask for every reply, the thinking and task lists in Chinese, and for "plan, then
  ask for review, then split into tasks" before coding. A brief that asks for English sets itself against those
  rules and costs reasoning tokens: leave the answer in Chinese, and use `--json-schema` when the output is parsed.
  The plan-first rule did not hold up a fully specified edit: in `accept-edits` mode, three runs of the same small
  change, two of them without saying it was approved, all edited the file directly.
- `agy -p "/config"` prints the settings in effect; on the test machine, among others, `agentMode auto` and
  `enableTerminalSandbox false`.
- Sign-in: `agy login --status` exits 0 when signed in. Quota: `agy usage` (Gemini and Claude/GPT buckets, each with
  weekly and five-hour limits). `agy mcp list` shows MCP servers; none were configured.

## Models and effort

`agy models` prints `id<TAB>label`. The effort is part of the id: `gemini-4-neon-{low,medium,high,xhigh}`,
`gemini-4-carbon-{low,medium,high}`, `gemini-4-hydrogen-{low,medium,high,xhigh}`, plus orchestrators and Claude
models. The saved default on the test machine is "Gemini 4 Neon (XHigh)", but the script always passes `--model`.
`agy -p "/effort"` reports `xhigh` with `low` to `xhigh` available, so this model has no `max`. An unknown `--model` fails at startup instead of falling back (exit 1, with a JSON result whose `status` is `ERROR`).

## Print mode: passing the prompt

- `-p "text"` takes the next argument as the prompt, even when it looks like a flag: `-p --model x` sends
  `--model` as the prompt and exits 2 with an explanation. `-p -` sends a literal `-`. `-p=` is an empty-prompt error.
- With no `-p` and the prompt piped to stdin, agy runs headless and reads the whole prompt from stdin. This is what
  `Invoke-Agy.ps1` does (UTF-8 in and out; Chinese and symbols such as `✓` survive).
- An empty positional argument is rejected (`unexpected argument ""`, exit 2). An empty flag value is not:
  `--conversation ''` is accepted.
- `--conversation <id>` continues a saved conversation with the same id (`num_turns` grows).
  An empty id silently starts a new one, which is why `Invoke-Agy.ps1` refuses an empty `-Conversation`.
- `--disable-slash-commands` stops a prompt that starts with `/` from being run as a command or skill.

## Deleting conversations

agy has no option to run without saving. On Windows, `agy conversations clean --yes <id> [<id>...]` deletes the
named conversations and their subagents, prints `Deleted N conversation(s), reclaimed X MB.` and exits 0.
`agy conversations clean --dry-run <id>...` changes nothing and prints
`Matched N main conversation(s) and M subagent(s) to delete (X MB on disk):`. Other filters include
`--older-than`, `--min-size` and `--keep-recent`. The script targets one UUID at a time.
For an unknown id, both `--dry-run` and `--yes` exit 1 with `Error: conversation "<id>" not found`.

Under `~\.gemini\antigravity-cli`, `clean` removes `conversations\<id>.db` but leaves the transcript in
`brain\<id>` (about 1 MB per run). After a successful clean, the script removes only the named UUID's folder
directly under `brain`, and only once its database is gone. If the database remains after exit 0, the script
reports that the conversation is still saved. A new conversation can have a folder before its
database appears, so never sweep for folders without databases. Subagent transcript folders (20 to 200 KB each)
also remain. No source of their ids was found, so the script leaves those folders alone.
The offline tests set `AGY_DATA_DIR` to a temporary folder for the wrapper's transcript cleanup.

With a missing `--conversation <id>`, agy failed in about 2 seconds without calling the model or starting another
conversation. The wrapper reported `status=ERROR exit=1`, `finished_reason: error` and
`error: conversation "<id>" not found`. The same error appeared on stderr. Even if the result echoes the id,
there is nothing to continue or delete. The script suggests starting again with a full brief.

## Output: events and result

`Invoke-Agy.ps1` passes `--output-format stream-json`: agy prints one JSON object per line on stdout as it works.

| Event | Fields |
|---|---|
| `init` | The first line: `conversation_id`, and `init` with `model`, `cwd` and `tools` (the tool names). |
| `step_update` | Each change of a step, in `step_update`: `step_index`, `state` (`ACTIVE`, `DONE`, `ERROR`), `step_type` (seen: `user_input`, `agent_response`, `tool`, `subagent`, `system_message`, `finish`); `text_delta`, a piece of what agy writes, on `agent_response`; `usage` and `duration_seconds` when a model step is done; `tool_name` and `tool_info` (`parameters`, and `error` with `type` and `message` when the call failed) on `tool`. |
| `result` | The last line. Its `result` is the object `--output-format json` prints alone (next table). |

A run that fails at the start prints only the `result` line (an unknown model, an unknown `--conversation`) or
nothing (an invalid schema, an unknown flag). A run with one write refused by rule printed 20 lines, its answer in
14 pieces of 1 to 36 characters; joined, the pieces gave the result's `response` exactly. In longer runs agy also
writes between tool calls, and `response` holds every step's text run together with nothing between them: a review
answered through a schema had a line of narration in front of its JSON in `response`, while `structured_output`
held the JSON alone. agy can hand part of a task to a subagent of its own: a `subagent` step (`tool_name`
`invoke_subagent`, with `subagent_info`); the subagent's own steps did not appear in the stream. `--input-format
stream-json` (stdin as JSON events) also exists; the script does not use it.

The result object:

| Field | Meaning |
|---|---|
| `conversation_id` | Pass to `--conversation` for a follow-up if the conversation was kept. |
| `status` | `SUCCESS` or `ERROR`. |
| `response` | The text agy wrote in the turn (Markdown, with `file:///` links), every step's run together. With a schema, the JSON as a string, after any such text. |
| `structured_output` | Present with `--json-schema`: the parsed object. `json_schema` echoes the schema. |
| `duration_seconds`, `num_turns` | Model time (startup adds about 5 s of wall time) and turns in the conversation. |
| `usage` | `input_tokens`, `output_tokens`, `thinking_tokens`, `cache_read_tokens`, `total_tokens`. |
| `denied_actions` | List of `{action, display_name}` refused because they needed an approval, when any were. |
| `finished_reason` | Only when the turn ended early: `print_timeout`, `interrupted` or `error`. |
| `error` | The error text when `status` is `ERROR`. |

An action a deny rule refuses is not in `denied_actions`, in either format: the model gets an error and carries on.
The stream shows it as a `tool` step in state `ERROR`, with a message like `Permission denied for
write_file(C:\...\blocked.txt). Matches user-configured deny rule.` The report's `tool errors` line lists every tool
step that ended in `ERROR` (each failed call had one such update) and marks `(denied)` those whose message names a
deny rule. The others are often harmless: in one read-only review, `read_file` failed 13 times (`file does not
exist`, `path is a directory, not a file`) and the review still came back complete.

## Exit codes and errors

- 0: the turn finished (it can still carry `denied_actions`).
- 1: startup error, for example an invalid `--json-schema` (the root must be `"type": "object"`), an unknown
  `--agent` or model, or an empty prompt. An unknown model still prints a JSON result, with `status: ERROR` and the
  reason in `error`; an invalid schema prints nothing on stdout, only `Error: invalid --json-schema: ...` on stderr.
- 2: bad command-line usage, such as `flags provided but not defined: -no-such-flag` on stderr; nothing on stdout.
- 3: the turn failed on a model or API error, or `--print-timeout` cut it short. stderr then has a line
  `AGY_ERROR: {"short_error":...,"status":...,"retryable":...,"reason":...}`; a timeout gives
  `"status":"DEADLINE_EXCEEDED","reason":"print_timeout"` and `status: ERROR` with an empty or partial answer.
- Without `--print-timeout`, a headless run has no time limit.

Even a run that fails at the start (an unknown model) gives a result with `status` and `conversation_id`, the latter
empty. How `Invoke-Agy.ps1` handles the output:

- stdout and stderr go to `events.jsonl` and `stderr.txt` as they arrive, readable with `Get-Content` meanwhile.
  `result.json` gets agy's result object as agy wrote it, and `response.md` the answer. The answer and `-Json` are
  taken from agy's text rather than from PowerShell objects, which would turn an answer that is only a date into a
  date in local time and round long decimals. The script adds `conversation_deleted` only to the printed
  `-Json` object, including the stand-in below.
- When the stream holds no result (no `result` event whose object has `status` and `conversation_id`, both
  strings), it reports `status=none` with the first stderr lines, and `-Json` prints the stand-in object.
- When there is no final answer (no result, or one with an empty `response`), the answer is the `text_delta` pieces
  agy streamed, each step's joined and the steps a blank line apart, and a `note` says so. A run killed at the hard
  limit keeps what it had written that way; one cut short by `--print-timeout` has its partial answer in `response`.
- A process agy starts (a dev server in `Auto` mode, say) can inherit agy's stdout and stderr. What it writes there
  is kept in `events.jsonl` with the rest. A line counts as one of agy's events only when its `event` is `init`,
  `step_update` or `result` and it holds the object of that name; other lines, a log line with an `event` key of
  its own included, are what the stand-in shows as `stdout`. The report, the answer and `-Json` use agy's own
  result, the last such `result` event, even when that process wrote other text in front of it on the same line.
- Such a process can also keep the outputs open after agy exits. The run is then collected 5 seconds after agy's
  exit, with everything agy printed, and a `note` line says so; that process is not stopped.

## Agent modes in headless runs

Same three-step task (read a file, create a file with the file tool, run `git status --short`) in a scratch git repo:

| Mode | File created | Command | Answer |
|---|---|---|---|
| none given (saved default `auto`) | yes | ran in agy's sandbox | complete, 69 s |
| `--settings '{"agentMode":""}'` (Default) | **yes** | auto-denied | **empty**: the turn ends when a tool needs approval |
| `--mode plan` | no | auto-denied | only what it said before the denial |
| Default plus deny rules `write_file(*)`, `edit_file(*)`, `command(*)` | no | denied by rule | **complete** |

So a tool that needs approval (which nobody can give headless) ends the turn, while an action blocked by an
explicit deny rule returns an error to the model and the turn continues. That is why `ReadOnly` uses deny rules.
Default mode is not read-only: its file tools write inside the workspace. Reading files outside the workspace
worked in every mode tried, even with `allowNonWorkspaceAccess` false. `--mode accept-edits` writes files and
asks (so is denied) for commands. Auto mode, per the changelog, also edits files outside the workspace without
asking when they belong to a git repository.

Terminal sandbox: with `enableTerminalSandbox false`, Auto mode still ran its commands in the sandbox, with or
without `--sandbox` (both tried, `gemini-4-neon-high`, about 23 s each). A command that ran `whoami` and read a file
under `AppData\Roaming` reported the same user as outside, then "Access to the path ... is denied" for the file,
which the sandbox blocks by default. It needed no review, and agy described its terminal call as
`BypassSandbox: false`. PowerShell inside the sandbox also printed that `InitializeDefaultDrives` failed for the
FileSystem provider, in the display language, before the output. `Invoke-Agy.ps1` passes `--sandbox` with Auto
anyway. Per the changelog, the sandbox needs Windows 11 24H2 or later; elsewhere agy turns it off and asks before
each command.

Stopping: when Claude Code stops a background task, the shell and the processes it started end at once and the
script's `finally` blocks do not run (tested with a child process and with `Invoke-Agy.ps1` on a stand-in agy). A
foreground call that passes its timeout is moved to the background rather than stopped.

## Permission rules

Passed per run with `--settings '{"permissions":{"deny":[...]}}'` (never saved). Observed:

- `write_file(*)`, `edit_file(*)`, `command(*)` match everything of that kind.
- `write_file(**)` matched nothing; `write_file(C:\dir\sub\*)` did not cover `sub\deep\file`.
- A folder written with a trailing separator, `write_file(C:\dir\sub\)` or `write_file(C:/dir/sub/)`, covers
  everything below it and nothing beside it.
- Command allow rules match the whole command exactly unless prefixed with `regex:`.
- The saved rules live under `permissions` in settings.json; `agy -p "/permissions"` lists them.

## Timings

Startup about 5 s. A one-word answer 8 to 10 s. Reading a couple of small files 15 to 35 s. Auto mode running one
command 18 to 70 s. A one-line edit in a 650-line script (Edit access) 45 s; a two-function change in a 10-line
script 32 to 40 s. Read-only reviews of a few hundred lines with a diff: 404, 526 and 704 s, with 58k to 98k output
tokens each (thinking included), when no length limit was asked for. A review of three files (about 800 lines)
asked for at most eight findings took 355 s; 44k of its 48k output tokens were thinking, so the answer itself
stayed near 4k. A review of a 74 KB diff across six files, at most ten findings through a schema, took 863 s and
112k output tokens, 108k of them thinking. Several runs at once take about as long as the slowest one: three small read-only runs from
one `Invoke-Agy.ps1` call took 17 s each and 17 s in all; seven runs at once also worked.

## Read-only slash commands

`agy -p "/config"`, `/permissions`, `/usage`, `/model`, `/effort`, `/skills` and `/help` print their answer
without starting a turn or using quota (add `--output-format json` for structured output).

## ACP (`agy acp`)

`agy acp` serves the Agent Client Protocol, JSON-RPC over stdio, which front ends such as T3 Code use to drive agy.
Tried with a small client and `gemini-4-neon-low`:

- `initialize` answered in 0.2 s and `session/new` in 2.3 to 2.8 s, against about 5 s of startup for each print-mode
  run. `initialize` offers loading, resuming, listing, forking and closing sessions; `session/set_model` and
  `session/set_mode` (`default`, `accept-edits`, `auto`, `plan`) worked, and each turn's token usage came in
  `usage_update` notifications.
- `agy acp` takes no `--settings` (it prints its usage and exits 1), so deny rules cannot be set for one run; only
  the saved `settings.json` applies. In `default` mode, which agy describes as asking before edits and commands, a
  file write inside the workspace went through without a permission request. Offered the client's `fs`
  capabilities, agy still read and wrote the files with its own tools. `plan` mode wrote a plan under
  `~\.gemini\antigravity-cli\brain\` and asked for approval instead of doing the task.
- The protocol has no way to ask for structured output, and agy's `initialize` offers none, so `--json-schema` has
  no counterpart.

`Invoke-Agy.ps1` stays with print mode. A run is one brief in and one result out; ACP's quicker start saves 2 to 3 s
on runs that take minutes, and it would cost the per-run deny rules and `--json-schema` and need a JSON-RPC client
that answers agy's requests. `--output-format stream-json` gives the progress that ACP's updates would.
