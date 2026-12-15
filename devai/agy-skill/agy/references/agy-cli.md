# agy CLI notes

Measured with agy 1.5.30 on 2026-12-14, on the Windows 11 machine (PowerShell 7.6) this skill was written on; the
startup errors under "Exit codes and errors" (unknown model, invalid schema, unknown flag) were checked again with
1.5.31. Check `agy --version`; if it has moved on, or this is another machine, re-test anything you rely on here.
`agy changelog` holds the release notes (large; search it).

## Contents

- Files and accounts
- Models and effort
- Print mode: passing the prompt
- JSON result
- Exit codes and errors
- Agent modes in headless runs
- Permission rules
- Timings
- Read-only slash commands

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
- `--conversation <id>` continues a saved conversation (`num_turns` grows). An empty id silently starts a new one,
  which is why `Invoke-Agy.ps1` refuses an empty `-Conversation`.
- `--disable-slash-commands` stops a prompt that starts with `/` from being run as a command or skill.

## JSON result

`--output-format json` prints one object on stdout:

| Field | Meaning |
|---|---|
| `conversation_id` | Pass to `--conversation` for a follow-up. |
| `status` | `SUCCESS` or `ERROR`. |
| `response` | The answer text (Markdown, with `file:///` links). With a schema, the JSON as a string. |
| `structured_output` | Present with `--json-schema`: the parsed object. `json_schema` echoes the schema. |
| `duration_seconds`, `num_turns` | Model time (startup adds about 5 s of wall time) and turns in the conversation. |
| `usage` | `input_tokens`, `output_tokens`, `thinking_tokens`, `cache_read_tokens`, `total_tokens`. |
| `denied_actions` | List of `{action, display_name}` that were refused, when any were. |
| `finished_reason` | Only when the turn ended early: `print_timeout`, `interrupted` or `error`. |
| `error` | The error text when `status` is `ERROR`. |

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

agy prints its result as one line of JSON ending in a newline; even a run that fails at the start (an unknown model)
gives `status` and `conversation_id`, the latter empty. How `Invoke-Agy.ps1` handles other output:

- When stdout holds no result (no JSON object with `status` and `conversation_id`), it reports `status=none` with the
  first stderr lines; the full stderr is in `stderr.txt`, and `-Json` prints the stand-in object.
- A process agy starts (a dev server in `Auto` mode, say) can inherit agy's stdout and stderr. What it writes there,
  before or after agy's line, is kept in `result.json` with the rest. The report, the answer and `-Json` use agy's
  own result, the last JSON object with `status` and `conversation_id`, even when that process wrote other text in
  front of it on the same line.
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
stayed near 4k. Several runs at once take about as long as the slowest one: three small read-only runs from
one `Invoke-Agy.ps1` call took 17 s each and 17 s in all; seven runs at once also worked.

## Read-only slash commands

`agy -p "/config"`, `/permissions`, `/usage`, `/model`, `/effort`, `/skills` and `/help` print their answer
without starting a turn or using quota (add `--output-format json` for structured output).
