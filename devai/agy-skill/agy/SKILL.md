---
name: agy
description: Delegate a self-contained task to Google's Antigravity CLI (agy) running Gemini 4 Neon at XHigh reasoning, as an independent second agent. Use it for long or token-heavy side tasks you would otherwise hand to a Claude subagent or workflow agent - reviewing a diff or a set of files for bugs, a second opinion on a design, root cause or plan, read-only investigation across many files, research, checking docs against code - and when several independent reviews should run in parallel. Also use it whenever the user mentions agy, Antigravity, Gemini or 谷歌, or asks for 交叉审查, 第二意见 or 让 Gemini 看看. Reviews and research run read-only; agy may also write code, which the user allows, in a separate git worktree or a disposable folder. Not for work that needs unwritten context from this conversation, for secrets, or for changing the user's working tree directly.
---

# agy: hand work to Gemini 4 Neon (XHigh)

agy is Google's Antigravity agent CLI, installed and signed in; the script takes it from `AGY_EXE`, then `PATH`, then
`%LOCALAPPDATA%\agy\bin\agy.exe`. Each run is a full agent with its own file reading and code search, so point it at
paths rather than pasting files. It does not see this conversation: everything it needs must be in the brief or in
files it can read.

Why use it: it answers at XHigh reasoning in roughly 20 seconds to a few minutes on the user's Gemini quota, and a
different model family catches different mistakes. The user finds Claude subagents too slow for long jobs and wants
to save Claude tokens, so long or token-heavy self-contained work goes to agy: reviews of real code, investigation
across many files, research, second opinions. Claude subagents and workflows are not ruled out: they suit shorter
side tasks and work that needs Claude Code's own tools. A lookup you can finish in a few tool calls is still quicker
done yourself, since every run costs at least ten seconds and some quota. You stay responsible for what you do with
its answer.

## Running it

Use `scripts\Invoke-Agy.ps1` in this skill's base directory, `~\.claude\skills\agy` (if the base directory shown
when the skill loaded is another one, use that). It needs PowerShell 7 (`pwsh`); Windows PowerShell 5.1
(`powershell.exe`) refuses it. Prefer the PowerShell tool and call it in-process:

```powershell
$agy = "$HOME\.claude\skills\agy\scripts\Invoke-Agy.ps1"
& $agy -WorkDir 'D:\repo' -PromptFile "$env:TEMP\agy-brief.md"
```

From the Bash tool, go through pwsh:
`pwsh -NoProfile -File "$USERPROFILE/.claude/skills/agy/scripts/Invoke-Agy.ps1" -WorkDir 'D:\repo' -PromptFile 'C:\...\agy-brief.md'`.
`-File` hands each argument over as plain text: `'a.md,b.md'` stays one file name, and an inline question that
starts with `-` is taken for a parameter name unless it follows `-Prompt`. For several briefs or folders, use
`-Command` with a PowerShell list. Start it with `\$ErrorActionPreference = 'Stop'` and end it with
`exit \$LASTEXITCODE`: without the first, a mistyped parameter or script path comes back as exit code 0; without
the second, every failure comes back as 1:
`pwsh -NoProfile -Command "\$ErrorActionPreference = 'Stop'; & '$USERPROFILE/.claude/skills/agy/scripts/Invoke-Agy.ps1' -WorkDir 'D:\repo' -PromptFile 'C:\...\a.md','C:\...\b.md'; exit \$LASTEXITCODE"`.

Write the brief to a UTF-8 file first (Write tool) and pass `-PromptFile`: no quoting trouble, no command-line
length limit, and the brief stays on disk. A one-line question can go inline as the first argument instead.

The script prints a short report, then agy's answer:

```
agy run: status=SUCCESS exit=0 time=36s access=ReadOnly model=gemini-4-neon-xhigh
conversation: deleted
tokens: input=10783 output=106 thinking=102
saved: C:\Users\...\AppData\Local\Temp\agy-runs\20261214-160501-3fa2c1
----- answer -----
...
```

If you may need a follow-up, **start with `-KeepConversation`**. The report then gives the id and how to use it:

```
conversation: 27e74a10-ea87-4aab-b111-f4516da3e4ce  (follow up with -Conversation 27e74a10-ea87-4aab-b111-f4516da3e4ce)
```

By default each successful run, follow-ups included, deletes its conversation after saving the run files.
If a run fails, times out, is killed or gives no final answer, the script keeps the conversation and shows
`delete: -DeleteConversation <id>` when it has an id. A cleanup failure adds a `note` and leaves the run's
status and exit code alone. Each brief in a batch follows these rules separately.

Extra lines appear only when relevant: `finished_reason`, `error`, `denied` (actions refused because they needed
an approval nobody can give headless), `tool errors` (tool calls that failed, often harmlessly, such as reading a
file that does not exist; `(denied)` marks those a deny rule refused, such as a write or a command under
`ReadOnly`), `stderr` notices, a `note` when a process agy started kept its output open after agy exited (the run
is then collected 5 seconds later) or when agy gave no final answer and the answer shown is the text it had
streamed, and a `hint` on what to do next.

agy reports its work as it goes, and the script saves it in the run's folder as it arrives: `events.jsonl` (one
JSON event per line: each step, tool call and piece of the answer, then agy's result) and `stderr.txt`. At the end
come `result.json` (agy's result, when it gave one) and `response.md` (the answer); `prompt.md` holds the brief.
Folders in `%TEMP%\agy-runs` older than a week are deleted at the next run, so copy anything worth keeping elsewhere.

| Parameter | Use |
|---|---|
| `-PromptFile` | The brief, as one or more files. Several run in parallel (see "Several runs at once"). |
| `-Prompt` | A one-line question instead of a file; the first argument needs no name. |
| `-WorkDir` | Folder agy starts in, usually the repository root. Default: the current location. |
| `-Access ReadOnly\|Edit\|Auto` | What agy may do (next section). Default `ReadOnly`. |
| `-AddDir` | Extra folders it should see, such as one holding a diff you prepared. |
| `-ProtectDir` | Existing folders its file tools must not write, for `Edit` and `Auto`, where an empty entry is an error, so a variable that came out empty cannot drop the protection unnoticed. `ReadOnly` ignores it. |
| `-Schema` | JSON schema, inline or a file, with `"type": "object"` at the root. The answer is then that JSON. |
| `-Conversation` | Continue a saved conversation using the id from its report. One brief only. |
| `-KeepConversation` | Keep the conversation after success. Include it on every round that may need another. |
| `-DeleteConversation <id>[,<id>...]` | Delete saved conversations. Use alone, without a brief or run options. All ids must be UUIDs. One line per id, exit 0 if all were deleted, 3 if any deletion failed. |
| `-TimeoutMinutes` | 1 to 240, default 20. agy then stops and returns what it has, with exit code 3; if it is still running 3 minutes later, it is killed (exit code 124). |
| `-Model` | Default `gemini-4-neon-xhigh`; `gemini-4-neon-high` is quicker. `agy models` lists the rest. |
| `-OutDir` | Where to save the run, instead of a new folder under `%TEMP%\agy-runs`. The script never deletes it. |
| `-Json` | Print agy's result on one line, or one `<label><TAB><json>` line per brief. When agy gave no result or could not be found, `{"exit_code":…,"stdout":…,"stderr":…}` stands in for it, plus `partial_response` when agy had streamed part of an answer. Its `stdout` leaves out agy's events, which are in `events.jsonl`. The script adds a boolean `conversation_deleted` to either object and leaves `result.json` as agy wrote it. |

Exit codes: 0 finished, 1 startup error (bad schema, unknown model), 2 bad arguments, 3 model or API failure or
timeout, 124 killed at the hard limit, 127 agy not found; with several briefs, the code furthest from 0, so a crash
(a negative code) is not hidden behind a success. The script's own checks (a missing file or folder, an empty
brief or conversation id, an empty `-ProtectDir` entry with `Edit` or `Auto`) throw before agy starts. A failed
run does not stop the commands after it in the same tool call, so read the report's `status=` line before relying
on what follows.

## Access levels

Left to itself, a headless agy run uses the mode saved in agy's settings. On the machine this skill was written on
that is Auto, which edits files without asking, even outside its workspace when they sit in a git repository. So
the script always sets the level explicitly:

- **ReadOnly** (default). agy reads and searches anywhere; file writes, edits and terminal commands are denied by
  rule. A refused action comes back to agy as an error and it carries on, so you still get an answer. It cannot
  run git, tests or scripts: put what it needs (a diff, a log, test output) in a file and pass that folder with
  `-AddDir`, or tell it which files to read.
- **Edit**. Its file tools may create and change files (accept-edits mode); commands stay denied.
- **Auto**. Edits plus terminal commands in agy's terminal sandbox (the script passes `--sandbox`); a command that
  would leave the sandbox goes to a second model for review first. For tasks that must run tests or builds. In
  testing, a sandboxed command could not read a file under `AppData\Roaming`. Per agy's changelog, the sandbox needs
  Windows 11 24H2 or later; without it, every command needs approval, which ends a headless turn.

The user allows agy to write files. When the task you hand agy is a code change (a fix, a refactor, tests, a
prototype), use `Edit`, or `Auto` when it must run tests or builds, without asking first. Reviews, research and
second opinions stay `ReadOnly`: a reviewer that fixes what it finds changes code nobody has checked, and you want
its findings to verify instead. Either way agy writes only in a disposable folder or a separate git worktree
outside the user's checkout, with the checkout passed to `-ProtectDir`: you and the user keep working in the
checkout, and agy's edits mixed into it could not be told apart from yours. A worktree starts from the last
commit. When the task depends on the user's uncommitted changes, carry them over first; otherwise agy works on
stale code (in testing, its new comment described the committed version of a function, not the one being edited):

```powershell
git -C 'D:\repo' worktree add --detach "$env:TEMP\agy-wt\task" HEAD
# Only when uncommitted changes matter. "diff HEAD" takes staged and unstaged changes together; plain "git diff"
# leaves the staged ones out, and its patch fails to apply to a file that has both. Tracked files only: copy new
# untracked files over by hand. Keep "--output=..." in quotes, or PowerShell splits it.
git -C 'D:\repo' diff HEAD --binary "--output=$env:TEMP\agy-wip.patch"
if ((Get-Item "$env:TEMP\agy-wip.patch").Length) { git -C "$env:TEMP\agy-wt\task" apply "$env:TEMP\agy-wip.patch" }
git -C "$env:TEMP\agy-wt\task" add -A     # staged, so a later `git diff` shows only agy's edits
```

Run agy there in a tool call of its own, in the background when it may take minutes:

```powershell
$agy = "$HOME\.claude\skills\agy\scripts\Invoke-Agy.ps1"
& $agy -WorkDir "$env:TEMP\agy-wt\task" -Access Edit -ProtectDir 'D:\repo' -PromptFile "$env:TEMP\agy-brief.md"
```

Then look at both trees:

```powershell
git -C "$env:TEMP\agy-wt\task" diff       # agy's edits; new files show up in `git status`
git -C 'D:\repo' status --short           # the user's checkout should look as before
```

`-ProtectDir` binds agy's file tools, not what its terminal commands write in `Auto`, which is why the last check
matters. Show the user the diff; apply it to their checkout only if they want it. Then remove the worktree with
`git -C 'D:\repo' worktree remove --force <path>` (`--force` because agy's edits are not committed).

## Writing the brief

agy starts from nothing. Brief it like a capable colleague who has never seen the project:

1. The goal and why it matters, in a sentence or two.
2. The exact scope: absolute paths, the diff or commit range, and what is out of scope.
3. What is already known or ruled out, so it does not redo that work. Leave out your own conclusions when you
   want an independent view; an agent handed a hypothesis tends to confirm it. State only facts you have checked:
   agy builds on the brief. In testing, a brief claiming the scripts ran under `Set-StrictMode` (they did not)
   came back with a confident, false high-severity finding built on that claim.
4. Constraints, such as what it must leave alone. Under `ReadOnly` it cannot run commands, so tell it to read
   files instead.
5. The answer you want back: for example findings with file:line evidence, severity and confidence, or a schema
   through `-Schema`. Ask it to say plainly what it could not verify. Bound the length too ("at most ten
   findings, a few lines each"): left alone, three XHigh reviews came back at about 44k tokens, all of which you
   then have to read.

agy loads the user's `~/.gemini/GEMINI.md`, when the machine has one, as rules it "MUST ALWAYS FOLLOW WITHOUT ANY
EXCEPTION", ahead of any other instruction. The user's rules require Chinese for every reply, for its thinking and
for task lists. So agy answers in Chinese, and you read the Chinese answer. The file is per machine: if answers
come back in another language, read it to see what applies. Do not ask it for another language: that sets the
brief against those rules and only costs reasoning tokens. When you will parse the result, use `-Schema`: the keys
come from your schema and free text stays Chinese. Give an `enum` for any value you will match on; without one, a
severity asked for in one word came back as `critical`. The same rules ask for a plan and a review before any
coding, but that did not hold up a fully specified edit: in testing, agy made it directly whether or not the brief
said it was approved. For an open-ended change, say whether you want it made or want a plan back.

A review brief, for example:

```markdown
Review an uncommitted change in the repository at D:\repo. The diff is in
C:\Users\me\AppData\Local\Temp\agy-ctx\change.diff; read the changed files themselves for context.

Goal: find real defects before this ships: wrong behaviour, races, unhandled errors, misleading messages.
Out of scope: style, naming, the files under docs/.
Already checked: the unit tests pass; the Windows-only code paths were exercised by hand.

You cannot run commands. Read files only and do not modify anything.

Report each finding as: file:line, severity (high/medium/low), the concrete failing scenario, and the evidence.
Mark what you infer without confirming it in the files. At most ten findings, a few lines each. If you find
nothing, say what you checked.
```

## Several runs at once

Pass several brief files to one call and they run in parallel, one agy process each, with the same `-WorkDir`,
`-Access` and other options:

```powershell
$agy = "$HOME\.claude\skills\agy\scripts\Invoke-Agy.ps1"
& $agy -WorkDir 'D:\repo' -PromptFile "$env:TEMP\review-runtime.md", "$env:TEMP\review-tests.md", "$env:TEMP\review-docs.md"
```

The output starts with an `agy batch:` line (exit code and time per brief), then one `===== <brief name> =====`
block per brief, each with its own report and answer; each run is saved in a subfolder named after its brief. The
exit code is the one furthest from 0. Runs that need different options can go in separate tool calls sent in the
same message, each with `run_in_background`. Do not start this script from several `ForEach-Object -Parallel`
runspaces of one PowerShell process: PowerShell's parameter caches are not thread-safe there and the calls fail
with "An item with the same key has already been added".

Give each run its own angle (correctness, tests, docs) rather than the same question three times. Three to five
at once is plenty. Gemini usage has weekly and five-hour limits; `agy usage` shows what is left.

## Long runs

Small questions take seconds, but XHigh reviews of real code take minutes: three reviews of a few hundred lines
each took 7, 9 and 12 minutes. Start any review with `run_in_background` and wait for the completion notice
instead of polling; meanwhile do work that does not depend on the answer. `-TimeoutMinutes` puts an upper bound
on a run. A foreground call that outlives the tool's timeout is not stopped: it moves to the background and goes on.

When the user asks how a long run is going, read its `events.jsonl`, which grows as agy works (do not poll it
otherwise). Pass `-OutDir` when you start a run you may want to look into; without it, the run's folder is the
newest one under `%TEMP%\agy-runs`. The tools agy called last, for example:

```powershell
Get-Content "$dir\events.jsonl" | ForEach-Object { try { ($_ | ConvertFrom-Json).step_update } catch { } } |
    Where-Object step_type -eq 'tool' | Select-Object -Last 5 step_index, state, tool_name
```

The `try` skips lines that are not JSON: the last line can be half written, and a process agy started can write
there too; without it, the first such line stops the whole pipeline. Read the file with `Get-Content`:
`[IO.File]::ReadAllText` fails while the script still has it open.

To end a run you no longer need, stop its task. That ends the shell together with every process it started, agy
included. An error in the script, Ctrl+C or a stopped pipeline also ends any agy process the script started, so
none is left using quota or, under `Edit` or `Auto`, changing files.

## Using the answer

- Treat agy's findings as claims from another reviewer. Check each one against the code before acting on it or
  passing it on; agy can be confidently wrong, and a run may have stopped early. Running something beats
  rereading: a claim about runtime behaviour can often be settled with a one-line command. For a review of tests,
  break the code on purpose in a scratch copy and see whether the tests fail. In testing, that caught gaps agy
  missed and disproved one of its claims.
- Tell the user what agy found, what you confirmed, what you rejected and why. Do not paste its whole output
  unless they ask for it.
- For follow-up questions, use `-Conversation <id>` to reuse agy's context. Omit `-KeepConversation` on the
  last round. If you kept a conversation and no longer need it, run `& $agy -DeleteConversation <id>`.
  A `hint` that the conversation is missing means it may have been deleted after the run. Start a new run
  with a full brief.
- When the status is not SUCCESS or the answer is empty, read the report's `error`, `finished_reason`, `denied`,
  `tool errors` and `hint` lines, adjust the brief or access level, and retry once.
- If you give up on a failed run or retry with a new brief instead of following up, use the report's `delete:`
  line to remove the conversation it kept. Otherwise failed runs pile up in the user's history.
- A `note` that agy gave no final answer means the answer shown is only what it had streamed when it stopped: treat
  it as unfinished, and say so if you pass any of it on.

## Troubleshooting

Quota: `agy usage`. Sign-in: `agy login --status`. Models: `agy models`. For permission rules, agy's events and
result fields, how each mode behaves headless, timings measured when this skill was written, and why the script
uses print mode rather than `agy acp`, read `references/agy-cli.md`.

## Privacy

Everything in the brief, and every file agy reads, goes to Google. The user set this skill up so that project work
can be delegated to agy, so sending project code is expected; never put secrets (keys, tokens, passwords, `.env`
contents) in a brief or point agy at them.
