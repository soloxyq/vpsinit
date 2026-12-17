---
name: codex
description: Delegate a self-contained task to the local OpenAI Codex CLI (codex exec) running GPT-6.3 Astra at reasoning effort ultra (xhigh plus automatic sub-agents), as an independent agent from another model family. Use it to hand off a code change - a list of review fixes, a feature, a refactor, tests - that Codex makes in a separate git worktree and returns as a diff for you to review; for checks that must run commands (tests, builds, git history) in a sandbox; and as a GPT cross-check beside agy on high-stakes reviews. Also use it whenever the user mentions codex, GPT, OpenAI or Astra, or asks to 让 codex 改, 让 codex 看看 or 交给 GPT. Reviews run in a read-only sandbox, and code changes never go into the user's checkout. Not for work that needs unwritten context from this conversation, for secrets, or for long read-only reviews and research, which the user's standing rule sends to agy.
---

# codex: hand work to GPT-6.3 Astra (ultra)

The OpenAI Codex CLI is installed through npm (`codex-cli` 0.178.0 when this was written) and signed in the way the
user's `~/.codex/config.toml` sets it up. Each run is a full agent: it reads files, runs shell commands inside
Codex's sandbox and, at effort ultra, spawns its own sub-agents. It does not see this conversation: everything it
needs must be in the brief or in files it can read.

Why use it: a different model family catches different mistakes, and unlike agy it can run commands even in its
read-only sandbox, so it can check its own work. Runs use the user's Codex quota, not Claude's, and the user says
that quota is ample. The split the user set in the global CLAUDE.md: agy (Gemini) takes long read-only reviews,
research and second opinions; Codex takes code changes and checks that need commands. Codex also serves as a GPT
cross-check beside agy, and takes anything the user hands to Codex by name. A lookup you can finish in a few
tool calls is still quicker done yourself: even a trivial run takes 5 to 30 seconds and sends 30k to 50k input
tokens.

## Running it

Use `scripts\Invoke-Codex.ps1` in this skill's base directory, `~\.claude\skills\codex` (if the base directory shown
when the skill loaded is another one, use that). It needs PowerShell 7 (`pwsh`). Prefer the PowerShell tool and call
it in-process:

```powershell
$codex = "$HOME\.claude\skills\codex\scripts\Invoke-Codex.ps1"
& $codex -WorkDir 'D:\repo' -PromptFile 'C:\path\to\brief.md'
```

From the Bash tool, go through pwsh:
`pwsh -NoProfile -File "$USERPROFILE/.claude/skills/codex/scripts/Invoke-Codex.ps1" -WorkDir 'D:\repo' -PromptFile 'C:\...\brief.md'`.
`-File` hands each argument over as plain text, so for several briefs use `-Command` with a PowerShell list, starting
with `\$ErrorActionPreference = 'Stop'` and ending with `exit \$LASTEXITCODE`; without them a mistyped parameter
comes back as exit code 0 and every failure as 1.

Write the brief to a UTF-8 file first (Write tool) and pass `-PromptFile`: no quoting trouble, no length limit, and
the brief stays on disk. Give each brief a file of its own, in the session's scratch folder or the task's folder: a
fixed name such as `%TEMP%\codex-brief.md` is overwritten by the next task or by another session. A one-line
question can go inline as the first argument instead.

The script prints a short report, then Codex's answer. In this example the brief asked for two sub-agents
to count the lines of two files.

```
codex run: status=SUCCESS exit=0 time=21s access=ReadOnly model=gpt-6.3-astra effort=ultra
session: deleted
tokens: input=78139 (cached 53845) output=240 reasoning=0
work: collab_tool_call=4, sub_agent_activity=2
protect: unchanged (D:\repo)
saved: C:\Users\...\AppData\Local\Temp\codex-runs\20261216-200612-3fa2c1
----- answer -----
A=37 B=58 DELEGATED=yes
```

If you may need a follow-up, **start with `-KeepSession`**. The report then gives the thread id and how to use it:

```
thread: 01a00000-0000-7000-8000-000000000001  (continue with -Resume 01a00000-0000-7000-8000-000000000001)
```

By default each successful run, follow-ups included, deletes its session after saving the run files.
If a run fails, times out, is killed or gives no answer, the script keeps the session and shows
`delete: -DeleteSession <id>` when it has an id. A cleanup failure adds a `note` and leaves the run's
status and exit code alone. Each brief in a batch follows these rules separately.

`work` counts what Codex did, apart from its messages and reasoning: `command_execution` (shell commands, with how
many failed), `file_change`, `collab_tool_call` and `sub_agent_activity` (spawning and waiting for sub-agents),
`tool_call`, `web_search` and so on. `reasoning` is whatever the provider reports, and so far that has been tiny even
at ultra (0 to 101 in short runs, 466 in a three-minute review with three sub-agents), so it says little about how
hard Codex thought.

Extra lines appear only when relevant: `files` (files Codex created, changed or deleted), `protect` (the
`-ProtectRepo` check), `error` (error events, including connection retries Codex recovered from), `stderr` (Codex's
own log lines, with URLs masked), `note`, and a `hint` on what to do next.

Each run is saved in its own folder: `prompt.md` (the brief as sent, with the run conditions the script appends),
`events.jsonl` (one JSON event per line, written as Codex works), `stderr.txt`, `response.md` (the answer),
`result.json` (with `-Schema`) and `summary.json` (the report's data). Folders in `%TEMP%\codex-runs` older than a
week are deleted at the next run, so copy anything worth keeping elsewhere.

| Parameter | Use |
|---|---|
| `-PromptFile` | The brief, as one or more files. Several run in parallel (see "Several runs, long runs"). |
| `-Prompt` | A one-line brief instead of a file; the first argument needs no name. |
| `-WorkDir` | The folder Codex works in. Default: the current location. With `Write`, a worktree or scratch folder, never the user's checkout. |
| `-Access ReadOnly\|Write` | Codex's sandbox: `read-only` (default) or `workspace-write` (next sections). |
| `-AddDir` | With `Write`: more folders Codex may write in. |
| `-Network` | With `Write`: let sandboxed commands use the network, which is off by default. |
| `-ProtectRepo` | The user's checkout. The script tells Codex never to write there and reports what changed in it during the run, as far as `HEAD` and `git status` show (files git ignores are not covered). With `Write` it refuses a `-WorkDir` or `-AddDir` that lies inside the checkout or contains it; a read-only run may work in the checkout itself. In either mode it refuses an `-OutDir` inside it. An empty value is an error, so a variable that came out empty cannot drop the check unnoticed. |
| `-Schema` | JSON schema, inline or a file, with `"type": "object"` at the root. The answer is then that JSON, also saved as `result.json`. |
| `-Resume` | Continue a saved session using the thread id from its report. One brief only. |
| `-KeepSession` | Keep the session after success. Include it on every round that may need another. |
| `-DeleteSession <id>[,<id>...]` | Delete saved sessions. Use alone, without a brief or run options. All ids must be UUIDs. One line per id, exit 0 if all were deleted, 3 if any deletion failed. |
| `-TimeoutMinutes` | Hard limit, default 60. The script then kills Codex's process tree (exit 124); the session stays resumable. |
| `-Effort` | Default `ultra`; also `max`, `xhigh`, `high`, `medium`, `low`. See the next section. |
| `-Model` | Default `gpt-6.3-astra`. `codex debug models` prints the catalog. |
| `-OutDir` | Where to save the run, instead of a new folder under `%TEMP%\codex-runs`. A relative path counts from the PowerShell location. Give each run a new folder: the script first deletes an earlier run's files there (`response.md`, `events.jsonl` and the rest). It never prunes the folder itself. |
| `-WithMcp` | Keep the MCP servers of the user's Codex config for this run; normally they are turned off. |
| `-Json` | Print the run's summary as one JSON line instead of the report. Both this line and `summary.json` include a boolean `session_deleted`. |

Exit codes: 0 success; 3 failed (Codex exited with an error, the turn failed, it gave no answer, or with `-Schema`
the answer was not JSON); 124 stopped at `-TimeoutMinutes`; 127 Codex not found. With several briefs, the code
furthest from 0. Bad arguments throw before Codex starts. Read the `status=` line before relying on the answer.

## Effort: what ultra does

The user chose gpt-6.3-astra at ultra. Ultra is a Codex setting, not a model one: the model's API accepts only
`none` to `max`. Per the installed catalog (`codex debug models`) and Codex's source, Codex sends the model's
multi-agent effort, which for gpt-6.3-astra is xhigh, and switches to proactive multi-agent mode, in which the main
agent may spawn sub-agents without being asked. So ultra is xhigh plus delegation, not deeper thinking than max.

- `ultra` (default): broad work that splits well, such as a fix list across several files or review plus tests.
- `max`: one hard problem that needs the deepest single line of reasoning.
- `high`: mechanical edits and quick checks; faster and cheaper.

Sub-agents need the session saved: with `--ephemeral`, Codex's first spawn failed with "no rollout found". So the
script never passes it. Only sessions that survive cleanup remain in the user's history (`codex resume`).

## Access levels and the sandbox

- **ReadOnly** (default): Codex reads anywhere and runs commands, but writes are blocked, temp files included, and
  commands have no network. It can run `git log`, `git diff` or a search; a test suite that writes temp files fails.
- **Write**: Codex writes under `-WorkDir`, the `-AddDir` folders and the temp folder; network stays off unless
  `-Network`.

Approval requests are turned off (`approval_policy="never"`): nobody can approve anything in a headless run, so a
command the sandbox blocks simply fails and Codex carries on.

The sandbox is a guard against accidents, not a wall. With Windows' elevated sandbox (`[windows] sandbox =
"elevated"` in Codex's config), write access is granted through ACLs for the `CodexSandboxUsers` group, and grants
from earlier Codex sessions stay. A checkout the user has worked on with Codex before usually still carries one. So
in Write mode Codex could write there if it tried, wherever the run starts: always give it a separate worktree and
pass the checkout to `-ProtectRepo`.

The script turns off the MCP servers in the user's Codex config for each run. Otherwise every run starts all of
their processes (about ten node and python processes for three servers when this was written), which costs memory
and start-up time. Codex keeps its own web search either way. `-WithMcp` keeps the servers, for a task that needs,
for example, a documentation server.

## Code changes in a worktree

Codex writes only in a separate git worktree outside the user's checkout. You and the user keep working in the
checkout, and Codex's edits mixed in there could not be told apart from yours. Each task gets a new folder that holds
its worktree, brief, run files and patch, so two tasks or two sessions never share a path.

A worktree starts from the last commit. When the task depends on the user's uncommitted changes, carry them over
first; otherwise Codex works on stale code. Prepare (the first line makes a failing git command stop the block; it
needs PowerShell 7.4 or later):

```powershell
$ErrorActionPreference = 'Stop'; $PSNativeCommandUseErrorActionPreference = $true
$repo = 'D:\repo'
$task = Join-Path $env:TEMP "codex-wt\$(Get-Date -Format yyyyMMdd-HHmmss)-$(Get-Random -Maximum 9999)"
$wt = "$task\wt"
$null = New-Item -ItemType Directory -Path $task
git -C $repo worktree add --detach $wt HEAD
# The next block only when uncommitted changes matter. "diff HEAD" takes staged and unstaged changes of tracked
# files together; the loop copies the untracked files (filter its list when only some are needed).
# --no-optional-locks keeps git from taking the index lock in a checkout where others may be committing. Keep
# "--output=..." in quotes, or PowerShell splits it.
git --no-optional-locks -C $repo diff HEAD --binary "--output=$task\wip.patch"
if ((Get-Item "$task\wip.patch").Length) { git -C $wt apply "$task\wip.patch" }
foreach ($f in git --no-optional-locks -C $repo -c core.quotepath=false ls-files --others --exclude-standard) {
    $null = New-Item -ItemType Directory -Force -Path (Split-Path "$wt\$f")
    Copy-Item -LiteralPath "$repo\$f" -Destination "$wt\$f"
}
# Always: record Codex's starting point as a tree id.
git -C $wt add -A
$base = git -C $wt write-tree
Set-Content "$task\base.txt" $base
"task=$task"
```

Variables do not carry over from one tool call to the next, so note the `task=` line and set `$task` again at the top
of each later block. Write the brief to `$task\brief.md`, then run Codex in a tool call of its own, in the background.
Use `-KeepSession` on the first round when you may want Codex to address review comments, as here.

```powershell
$task = '<the task= line>'
& "$HOME\.claude\skills\codex\scripts\Invoke-Codex.ps1" -WorkDir "$task\wt" -Access Write -ProtectRepo 'D:\repo' `
    -PromptFile "$task\brief.md" -OutDir "$task\run1" -TimeoutMinutes 90 -KeepSession
```

Then collect what Codex did. A plain `git diff` leaves out the files it created, so stage everything and compare
with the starting tree:

```powershell
$ErrorActionPreference = 'Stop'; $PSNativeCommandUseErrorActionPreference = $true
$task = '<the task= line>'; $wt = "$task\wt"; $base = Get-Content "$task\base.txt"
git -C $wt add -A
git -C $wt diff --cached --stat $base
git -C $wt diff --cached --binary $base "--output=$task\codex.patch"
```

`codex.patch` is everything Codex changed, new and deleted files included, and none of the user's own uncommitted
work. Review:

- Read the patch against the brief, hunk by hunk.
- The report's `protect:` line. `CHANGED` means something wrote to the user's checkout during the run: Codex, or
  someone else who works there (the user, their own Codex session, Gemini). Find out which before going on.
- Rerun the tests yourself in the worktree; do not take Codex's word that they passed.
- For a second round, write your review notes as a brief and pass `-Resume <thread>` with the same `-WorkDir`,
  `-Access Write` and `-ProtectRepo`, and a new `-OutDir` (`$task\run2`). Omit `-KeepSession` on the last round so
  success deletes the session. Run the collect block again to get a patch covering both rounds.
- If the task ends without another round, delete the session you kept with
  `& "$HOME\.claude\skills\codex\scripts\Invoke-Codex.ps1" -DeleteSession <thread>`.

Show the user the patch, and apply it to their checkout only when they say so:

```powershell
$ErrorActionPreference = 'Stop'; $PSNativeCommandUseErrorActionPreference = $true
$repo = 'D:\repo'; $task = '<the task= line>'
git -C $repo apply --check "$task\codex.patch"    # fails, naming the files, if the checkout has moved on since
git -C $repo apply "$task\codex.patch"            # changes the working tree only; the user's index stays as it was
```

When the check fails, tell the user which files no longer match instead of forcing the patch in. "trailing
whitespace" lines from `git apply` are warnings about CRLF files, not failures. When the task is over, remove the
worktree and the folder (`--force` because Codex's edits are not committed):

```powershell
$repo = 'D:\repo'; $task = '<the task= line>'
git -C $repo worktree remove --force "$task\wt"
Remove-Item -LiteralPath $task -Recurse -Force
```

## Writing the brief

Codex starts from nothing. Brief it like a capable colleague who has never seen the project:

1. The goal and why it matters, in a sentence or two.
2. The exact scope: absolute paths, the diff or commit range, and what is out of scope.
3. What is already known or ruled out. State only facts you have checked, since Codex builds on the brief. Leave
   your own conclusions out when you want an independent view: an agent handed a hypothesis tends to confirm it.
4. Constraints: what it must leave alone, and for a change, the command that runs the tests.
5. The answer you want back. For a review: findings with file:line, severity, the failing scenario and evidence, what
   it could not verify, and a bound such as "at most ten findings". For a change: what it changed, what it ran and
   with what result, and what it could not verify. For an open-ended change, say whether to make it or to return a
   plan.

The script appends "run conditions" to every brief: headless with nobody to ask, the final message is the only text
returned, what the sandbox allows, where it may write, and to leave changes uncommitted and the `-ProtectRepo`
checkout alone. No need to repeat them.

Codex also loads `AGENTS.md` files: the user's `~/.codex/AGENTS.md` (their standing rules for Codex) and any
`AGENTS.md` in the repository, so a brief need not repeat what those say. Unless one of them sets a language, Codex
answers in the language of the brief; say so in the brief when you want another.

With `-Schema`, follow OpenAI's structured-output rules: every object lists all its properties in `required` and
sets `"additionalProperties": false`. Give an `enum` for any value you will match on.

## Several runs, long runs

Several `-PromptFile` briefs in one call run in parallel, one Codex process each, with the same options; the output
starts with a `codex batch:` line, then one `===== <brief name> =====` block per brief, each saved in a subfolder
named after its brief. Keep it to two at once when free memory is tight (it was about 2 GB when this was written):
each ultra run may also spawn sub-agents. Give each its own angle rather than the same question twice.

Ultra on real code takes minutes. Start any real task with `run_in_background` and wait for the completion notice
instead of polling; meanwhile do work that does not depend on the answer. When the user asks how a run is going, read
its `events.jsonl` (pass `-OutDir` when you start a run you may want to look into):

```powershell
Get-Content "$dir\events.jsonl" | ForEach-Object { try { $_ | ConvertFrom-Json } catch { } } |
    Where-Object type -eq 'item.completed' | Select-Object -Last 5 |
    ForEach-Object { '{0}: {1}' -f $_.item.type, ($_.item.command ?? $_.item.tool ?? '') }
```

The `try` skips a half-written last line. To end a run you no longer need, stop its task. Ctrl+C, a stopped pipeline
or an error inside the script also kills Codex's whole process tree, so nothing is left running, using quota or
changing files.

## Using the answer

- Treat Codex's findings as claims from another reviewer, and its "tests pass" as a claim too. Check each against
  the code before acting on it or passing it on. Running something beats rereading.
- Tell the user what Codex found or changed, what you confirmed, what you rejected and why. Do not paste its whole
  output unless they ask for it.
- When the status is not SUCCESS, read the `error`, `stderr`, `note` and `hint` lines, adjust the brief or the
  options, and retry once. After a timeout, `-Resume` continues where the session stopped. If the `hint` says
  the session is missing, it may have been deleted after the run. Start a new run with a full brief.
- If you give up on a failed run or retry with a new brief instead of resuming, use the report's `delete:`
  line to remove the session it kept. Otherwise failed runs pile up in the user's history.

## Privacy

Everything in the brief, and every file Codex reads, goes to the model provider configured in `~/.codex/config.toml`.
Sending project code is expected; never put secrets (keys, tokens, passwords, `.env` contents) in a brief or point
Codex at them. Never print the output of `codex login status` or values from `~/.codex/config.toml`: the file can
hold provider endpoints, API keys and tokens. The script reads only the names of its `[mcp_servers.<name>]` tables.

## Troubleshooting

`codex exec --help` and `codex exec resume --help` list the options; `codex debug models` prints the model catalog,
including each model's reasoning levels (large: filter it by `slug`); `codex features list` shows feature flags;
`codex doctor` checks the installation. For the event format, how ultra is resolved, the sandbox and MCP findings,
and timings measured when this skill was written, read `references/codex-cli.md`.
