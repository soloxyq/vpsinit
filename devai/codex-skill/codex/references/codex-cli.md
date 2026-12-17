# Codex CLI facts behind this skill

Checked on 2026-12-16 with `codex-cli` 0.178.0 on Windows 11, unless a line says otherwise. Read this when a run
behaves unexpectedly or before changing `scripts/Invoke-Codex.ps1`.

## Installation and launch

- Installed through npm: `codex.cmd`, `codex.ps1` and `codex` sit next to `node.exe`; the JavaScript launcher is
  `node_modules\@openai\codex\bin\codex.js`, and the native binary (about 380 MB) is under
  `node_modules\@openai\codex-win32-x64\vendor\x86_64-pc-windows-msvc\bin\codex.exe`.
- The script starts `node.exe codex.js ...`, as `codex.cmd` does, so the launcher can set up what the binary
  expects. `CODEX_EXE` overrides the target (a `codex.js` or a `codex.exe`); the offline tests use it for their fake.
- Arguments go through `Start-Process` as one command line quoted by MSVC rules, so a value such as
  `approval_policy="never"` reaches Codex with its quotes. The brief goes in on stdin (`-` as the prompt) from
  `prompt.md`; stdout (the JSON events) and stderr go straight to files, so `events.jsonl` grows as Codex works.
- Processes seen under one run: `node.exe`, `codex.exe` (twice in Write mode), `codex-code-mode-host.exe`,
  `codex-command-runner-0.178.0.exe`, `codex-windows-sandbox-setup.exe` (Write mode, first use of a folder),
  `conhost.exe`, plus the shells Codex runs. Sub-agents run inside `codex.exe`, not as extra processes.

## Codex configuration that matters here (never print the file's values)

`~/.codex/config.toml` (or `config.toml` under `CODEX_HOME`) is the user's own. It can hold provider endpoints, API
keys and tokens, so the script reads only the names of its `[mcp_servers.<name>]` tables. Settings that showed up in
the tests:

- `model` and `model_reasoning_effort`: the script always passes its own (`-m`, `-c model_reasoning_effort=...`).
  The configured effort when this was written was `low`, so a run without the override is much shallower.
- `[windows] sandbox = "elevated"`: see "Sandbox" below.
- `[mcp_servers.<name>]`: three servers were configured, started through `uvx` and `npx`.
- `[projects.<path>]` trust entries: runs without `--trust` left them unchanged.
- `~/.codex/AGENTS.md` holds the user's standing rules for Codex; it set no language.

## Command line the script builds

```
codex exec --json -o <run>\response.md --skip-git-repo-check -m gpt-6.3-astra
  -c model_reasoning_effort="ultra" -c approval_policy="never"
  -c mcp_servers.<name>.enabled=false   (once per configured server)
  [--output-schema <run>\schema.json] [-c sandbox_workspace_write.network_access=true]
  --sandbox read-only|workspace-write --color never -C <WorkDir> [--add-dir <dir> ...] -
```

- `--skip-git-repo-check`: without it `codex exec` refuses a folder outside a git repository.
- `approval_policy="never"`: without it, every headless run warns "This thread is configured to ask a human for
  approval. `codex exec` runs non-interactively and immediately rejects approval requests it receives."
- MCP servers: `-c mcp_servers={}` did not stop them (fetch, uvx, python and npx processes were still seen); setting
  `mcp_servers.<name>.enabled=false` for each server did. Names that need quoting in TOML cannot be passed this
  way; the script then reports them as still on.
- No `--ephemeral`: with it, an ultra run's first sub-agent spawn failed with `collab spawn failed: ... failed to
  load model context for thread ...: no rollout found for thread id ...`; Codex retried with another tool and
  succeeded. Saved sessions also make `-Resume` possible.
- No `--trust`: it saves trust for the folder in `config.toml`. Runs without it left the trusted-project list
  unchanged.
- `codex exec resume <id>` accepts `-c`, `-m`, `--json`, `-o`, `--output-schema`, `--skip-git-repo-check` and
  `--ephemeral`, but not `--sandbox`, `-C`, `--add-dir` or `--color`. The script passes the sandbox as
  `-c sandbox_mode="..."` and starts the process in `-WorkDir`. A resumed run answered from the earlier turn's
  context (same thread id, 5 s).
- A prompt read from an empty stdin fails at once with "No prompt provided via stdin." before the config is checked.

## Deleting sessions

With `codex-cli` 0.178.0, `codex delete --force <UUID>` deletes the saved session and its sub-agent sessions
without prompting, prints `Deleted session <id>.` and exits 0. Without `--force` it requires an interactive
terminal. Sub-agents load the saved session during a run, so the script waits until the run succeeds and its
files are saved before deleting it. `-KeepSession` leaves it available for `-Resume`. Both `summary.json` and
the `-Json` line record `session_deleted`.

After the wrapper deleted an ultra run's session, the main session file and both sub-agent session files
were gone. A second `codex delete --force` for the same id exited 1 with `Error: failed to delete session`.

Resuming a missing id failed in about 1 second without calling the model or starting a new session.
The wrapper reported `status=FAILED exit=3`, with this line on stderr:

```
Error: thread/resume: thread/resume failed: no rollout found for thread id <id> (code -32600)
```

The script suggests starting again with a full brief. A sub-agent spawn can also report "no rollout found"
(see `--ephemeral` above), so those words alone do not identify a missing session on resume.

## Reasoning effort

- Codex's own values: `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, `ultra`, `persistent`; any other
  string is passed through as a custom value. The model's API rejected one with: `Supported values are: 'none',
  'minimal', 'low', 'medium', 'high', 'xhigh', and 'max'.`
- `codex debug models` for gpt-6.3-astra: `supported_reasoning_levels` low, medium, high, xhigh, max, ultra,
  persistent; `default_reasoning_level` low; `multi_agent_reasoning_effort` xhigh; `multi_agent_version` v2;
  `context_window` 272000 (`max_context_window` 872000); `truncation_policy` 10000 tokens; `shell_type`
  unified_exec; service tier "priority" ("Fast").
- Codex source (`resolve_reasoning_effort` in `codex-rs/protocol/src/openai_models`): ultra is sent as the model's
  `multi_agent_reasoning_effort` when that is a supported non-ultra level, else as `max`, else as the highest other
  supported level, else `medium`. `persistent` is sent as `disabled`. Other values are sent unchanged.
- Codex source (`core/src/session/multi_agents.rs`): an effective effort of ultra selects the proactive multi-agent
  mode, in which sub-agents may be spawned without an explicit request; any other effort allows them only when asked.
  The catalog describes ultra as "Maximum reasoning with automatic task delegation".
- Feature flags here: `multi_agent` (deprecated) on, `multi_agent_v2` (stable) off. Ultra runs still spawned
  sub-agents through `spawn_agent` and `wait`.

## JSON events (`--json`)

One JSON object per line on stdout:

| `type` | Fields used |
|---|---|
| `thread.started` | `thread_id`: the id for `-Resume` if the session was kept |
| `turn.started` | none |
| `item.started`, `item.completed` | `item.id`, `item.type` and per-type fields |
| `turn.completed` | `usage`: `input_tokens`, `cached_input_tokens`, `cache_write_input_tokens`, `output_tokens`, `reasoning_output_tokens` |
| `turn.failed` | `error.message` |
| `error` | `message` (also for connection retries Codex recovers from) |

Item types seen: `agent_message` (`text`), `reasoning`, `command_execution` (`command`, `exit_code`, `status`,
`aggregated_output`), `file_change` (`changes[]` with `path` and `kind`: add, update, delete), `collab_tool_call`
(`tool`: `spawn_agent`, `wait`; `sender_thread_id`, `receiver_thread_ids`, `status`), `sub_agent_activity` (`kind`),
`tool_call` (`tool`) and `web_search`. Codex's documentation also lists `mcp_tool_call` and `todo_list`. The provider
reported `reasoning_output_tokens` as 0 to 101 in the short runs and as 466 in a 175 s review with three sub-agents,
so the number is too small to say how hard Codex thought.

## Sandbox

- `[windows] sandbox = "elevated"`: Codex grants access through ACLs for the local group `CodexSandboxUsers` and
  runs commands under sandbox accounts. Grants persist: a checkout the user had worked on with Codex before still
  carried `CodexSandboxUsers:(OI)(CI)(M)` (shown by `icacls`), so a Write-mode run started elsewhere could still
  write there.
- read-only: a `New-Item` in the work folder failed and nothing was written. workspace-write: Codex's banner lists
  the writable roots as `[workdir, /tmp, $TMPDIR]`; a file in the work folder was created.
- Network for sandboxed commands is off unless `sandbox_workspace_write.network_access=true`. Codex's own web
  search is a model tool and is not affected.

## The `-ProtectRepo` check

- The script records the checkout's state before it writes its own run folders and again after every run has ended:
  `HEAD`, plus each entry of `git --no-optional-locks status --porcelain=v1 -z -uall` stamped with its file's size
  and write time. So a new change shows up, and so does a further edit to a file that was already modified.
- With `-z`, paths come unquoted, and a rename's new path is followed by its old path as the next entry. Git's
  output is read as UTF-8 through `ProcessStartInfo`, so a path with Chinese characters comes through intact.
- `--no-optional-locks`: a plain `git status` may refresh the index and hold `index.lock` while someone else commits
  in the same checkout.
- What it cannot see: a write to a file that git ignores, and an unmodified tracked file changed and put back within
  the run. It also cannot tell who made a change: Codex, the user, or another agent working there.
- With `-Access Write` the script refuses a `-WorkDir` or `-AddDir` inside the checkout or containing it, and in any
  mode an `-OutDir` inside it. A relative `-OutDir` is resolved against the PowerShell location, because
  `[IO.Path]::GetFullPath` would use the process's current directory, which PowerShell does not move.

## Stopping a run

- At the time limit, and in a `finally` block for Ctrl+C or an error, the script runs `taskkill /PID <id> /T /F`,
  waits up to 5 s, then calls .NET's `Kill($true)` and waits again. If the launcher still lives, the report says so.
- The script sets `$PSNativeCommandUseErrorActionPreference = $false` for itself. A script called with `&` inherits
  the caller's value, and with `$true` a failing `taskkill` (exit 128 for a process that is already gone) threw a
  `NativeCommandExitException` before the second kill.

## The worktree recipe, as tested

Run on 2026-12-16 in a throwaway repository, with hand-made edits standing in for Codex:

- A plain `git diff` in the worktree listed 3 of 6 changes: the three created files were missing. After
  `git add -A`, `git diff --cached --binary <tree from write-tree>` listed all six, including a binary file and a
  file with a Chinese name, and none of the user's carried-over edits.
- A second round of edits followed by the same two commands gave one patch covering both rounds.
- `git apply --check` on a checkout whose file had changed since failed with `error: patch failed: a.txt:2` and
  `error: a.txt: patch does not apply`.
- `git apply` without `--index` changed only the working tree of the target checkout: an edit the user had staged
  stayed staged as it was, and created files arrived as untracked files.
- Untracked files copied into the worktree by the `ls-files --others --exclude-standard` loop, one of them with a
  Chinese name in a folder with a space, became part of the starting tree. Edits to them came out as ordinary
  changes in the patch and applied to the still untracked files in the checkout.

## Measured runs (2026-12-16)

| Run | Effort | Time | Input tokens (cached) | Output |
|---|---|---|---|---|
| Reply "OK", read-only, no MCP setting | ultra | 5 s | n/a | correct |
| Read a file, try one write, read-only | low (config default) | 21 s | 49,524 (33,026) | 120 |
| Two sub-agents count lines, read-only | ultra | 21 to 31 s | 78,139 to 94,319 (53,845 to 65,385) | 240 to 312 |
| Follow-up through `-Resume` | ultra | 5 s | 94,076 (65,234) | 247 |
| Create a file, Write mode, `-Schema` | high | 14 s | 48,173 (23,234) | 153 |
| Review of this skill's four files, read-only: 3 sub-agents, 13 commands, 3 web searches | ultra | 175 s | 524,309 (426,323) | 3,000 |
| Read a file and repeat it, read-only, MCP off, `-ProtectRepo` | ultra | 22 s | 31,612 (29,312) | 160 |

A strict schema (`additionalProperties: false`, every property in `required`) was accepted and answered exactly.
