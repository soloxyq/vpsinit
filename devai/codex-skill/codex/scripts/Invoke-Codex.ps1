#requires -Version 7.3
<#
.SYNOPSIS
    Runs the OpenAI Codex CLI (codex exec) headless on one or more briefs, then prints a short report and Codex's answer.
.DESCRIPTION
    When and how to use it: SKILL.md one folder up. Defaults: model gpt-6.3-astra, reasoning effort ultra (xhigh plus
    automatic sub-agents), read-only sandbox and the user's MCP servers off for the run. Success deletes the session
    unless -KeepSession is set for a later -Resume. Use -DeleteSession alone to remove saved sessions.
    Exit codes: 0 success; 3 Codex failed, gave no usable answer or -DeleteSession failed; 124 stopped at
    -TimeoutMinutes; 127 Codex not found. With several briefs, the code furthest from 0. Bad arguments throw before
    Codex starts.
#>
[CmdletBinding()]
param(
    [Parameter(Position = 0)][string]$Prompt,
    [string[]]$PromptFile,
    [string]$WorkDir,
    [ValidateSet('ReadOnly', 'Write')][string]$Access = 'ReadOnly',
    [string[]]$AddDir,
    [switch]$Network,
    [string]$ProtectRepo,
    [string]$Schema,
    [string]$Resume,
    [switch]$KeepSession,
    [string[]]$DeleteSession,
    [ValidateRange(0.05, 480)][double]$TimeoutMinutes = 60,
    [string]$Model = 'gpt-6.3-astra',
    [ValidateSet('low', 'medium', 'high', 'xhigh', 'max', 'ultra')][string]$Effort = 'ultra',
    [string]$OutDir,
    [switch]$WithMcp,
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
# Not inherited from a caller that set it to $true: a taskkill that fails must fall through to the .NET tree kill.
$PSNativeCommandUseErrorActionPreference = $false
$Utf8 = [Text.UTF8Encoding]::new($false)
$ExitCodes = @{ SUCCESS = 0; FAILED = 3; TIMEOUT = 124; NOT_FOUND = 127 }
$Uuid = '\A[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}\z'
$TaskKill = Join-Path $env:SystemRoot 'System32\taskkill.exe'

function ConvertTo-Win32Arg([string]$Value) {
    # Quotes one argument by the MSVC runtime rules that node.exe and codex.exe split their command line with.
    if ($Value.Length -and $Value -notmatch '[\s"]') { return $Value }
    $sb = [Text.StringBuilder]::new('"')
    $slashes = 0
    foreach ($ch in $Value.ToCharArray()) {
        if ($ch -eq [char]'\') { $slashes++; continue }
        $count = if ($ch -eq [char]'"') { 2 * $slashes + 1 } else { $slashes }
        [void]$sb.Append([char]'\', $count).Append($ch)
        $slashes = 0
    }
    [void]$sb.Append([char]'\', 2 * $slashes).Append([char]'"')
    $sb.ToString()
}

function Find-CodexLauncher {
    # CODEX_EXE (codex.js or codex.exe), else the npm install's codex.js next to codex.cmd, else codex.exe on PATH.
    $target = $env:CODEX_EXE
    if (-not $target) {
        $shim = Get-Command codex.cmd -CommandType Application -ErrorAction Ignore | Select-Object -First 1
        $js = if ($shim) { Join-Path (Split-Path $shim.Source) 'node_modules\@openai\codex\bin\codex.js' }
        $target = if ($js -and (Test-Path -LiteralPath $js -PathType Leaf)) { $js }
        else { (Get-Command codex.exe -CommandType Application -ErrorAction Ignore | Select-Object -First 1).Source }
    }
    if (-not $target -or -not (Test-Path -LiteralPath $target -PathType Leaf)) { return }
    if ($target -notlike '*.js') { return [pscustomobject]@{ File = $target; Prefix = @() } }
    $node = (Get-Command node.exe -CommandType Application -ErrorAction Ignore | Select-Object -First 1).Source
    if ($node) { [pscustomobject]@{ File = $node; Prefix = @($target) } }
}

function Get-McpServerName {
    # Names of the [mcp_servers.<name>] tables in Codex's config.toml. Only names are read, never values.
    $codexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $HOME '.codex' }
    $config = Join-Path $codexHome 'config.toml'
    if (-not (Test-Path -LiteralPath $config -PathType Leaf)) { return }
    $names = foreach ($line in [IO.File]::ReadAllLines($config)) {
        if ($line -match '^\s*\[\s*mcp_servers\s*\.\s*("?)([^".\]]+)\1\s*\]') { $Matches[2] }
    }
    $names | Select-Object -Unique
}

function Hide-Sensitive([string]$Text) {
    $Text -replace 'https?://[^\s"''<>]+', '<url>' -replace '[\w.+-]+@[\w-]+\.[\w.-]+', '<email>' -replace '(?i)\b(bearer\s+|sk-)[\w.-]{8,}', '$1<redacted>'
}

function Limit-Text([string]$Text, [int]$Max = 300) {
    $flat = ($Text -replace '\s+', ' ').Trim()
    if ($flat.Length -gt $Max) { $flat.Substring(0, $Max) + ' ...' } else { $flat }
}

function Remove-CodexSession([string]$Id) {
    # Only return a diagnostic on failure. Keep the CLI's own output out of the report and -Json.
    if ($Id -notmatch $Uuid) { return 'Codex gave no valid thread id.' }
    if (-not $launcher) { return 'Codex not found.' }
    $deleteArgs = $launcher.Prefix + @('delete', '--force', $Id)
    try {
        $output = & $launcher.File @deleteArgs 2>&1
        if ($LASTEXITCODE) { "codex delete exited $LASTEXITCODE. " + (Limit-Text (Hide-Sensitive ($output -join ' '))) }
    } catch {
        Limit-Text (Hide-Sensitive $_.Exception.Message)
    }
}

function Get-SafeName([string]$Name) {
    # A brief's file name as a folder name: Windows drops trailing dots and spaces, so "work." would alias "work",
    # and "..." would point at the parent folder.
    $safe = ($Name -replace '[\\/:*?"<>|\x00-\x1f]', '_').Trim().TrimEnd('.', ' ')
    if ($safe) { $safe } else { 'brief' }
}

function Test-PathWithin([string]$Path, [string]$Folder) {
    ($Path.TrimEnd('\') + '\').StartsWith($Folder.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)
}

function Invoke-GitText([string]$Repo, [string[]]$GitArgs) {
    # git's output read as UTF-8 whatever the console code page, so non-ASCII paths come through intact.
    # --no-optional-locks: others commit in the protected checkout, and a plain `git status` may refresh the index
    # and hold index.lock while they do.
    $psi = [Diagnostics.ProcessStartInfo]::new((Get-Command git.exe -CommandType Application | Select-Object -First 1).Source)
    foreach ($a in @('--no-optional-locks', '-C', $Repo) + $GitArgs) { $psi.ArgumentList.Add($a) }
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = $Utf8
    $p = [Diagnostics.Process]::Start($psi)
    $err = $p.StandardError.ReadToEndAsync()
    $out = $p.StandardOutput.ReadToEnd()
    $p.WaitForExit()
    if ($p.ExitCode) { throw "git $($GitArgs -join ' ') failed in ${Repo}: $($err.Result.Trim())" }
    $out
}

function Get-RepoState([string]$Repo) {
    # HEAD plus every status entry with the size and write time of its file, so a further edit to a file that was
    # already modified shows up too. With -z, paths come unquoted, and a rename's new path is followed by its old one.
    $head = try { (Invoke-GitText $Repo @('rev-parse', '--verify', '-q', 'HEAD')).Trim() } catch { '' }
    $tokens = @((Invoke-GitText $Repo @('status', '--porcelain=v1', '-z', '-uall')) -split "`0" | Where-Object { $_ })
    $entries = for ($i = 0; $i -lt $tokens.Count; $i++) {
        $xy = $tokens[$i].Substring(0, 2)
        $path = $tokens[$i].Substring(3)
        $label = "$xy $path"
        if ($xy -match '[RC]') { $i++; $label += " (from $($tokens[$i]))" }
        $file = Join-Path $Repo $path
        $stamp = if (Test-Path -LiteralPath $file -PathType Leaf) {
            $item = Get-Item -LiteralPath $file -Force
            '{0}@{1}' -f $item.Length, $item.LastWriteTimeUtc.Ticks
        } else { '-' }
        "$label [$stamp]"
    }
    [pscustomobject]@{ Head = $head; Entries = @($entries) }
}

function Compare-RepoState($Before, $After) {
    $now = @($After.Entries | Where-Object { $_ -notin $Before.Entries })
    $was = @($Before.Entries | Where-Object { $_ -notin $After.Entries })
    [ordered]@{
        repo        = $ProtectRepo
        changed     = [bool]($Before.Head -ne $After.Head -or $now.Count -or $was.Count)
        head_before = $Before.Head
        head_after  = $After.Head
        now         = $now
        was         = $was
    }
}

function Read-CodexEvent([string]$Path) {
    $r = [pscustomobject]@{
        ThreadId = $null; Usage = $null; Work = [ordered]@{}; FailedCommands = 0; TurnFailed = $false; LastMessage = $null
        Files = [Collections.Generic.List[string]]::new(); Errors = [Collections.Generic.List[string]]::new()
    }
    if (-not (Test-Path -LiteralPath $Path)) { return $r }
    foreach ($line in Get-Content -LiteralPath $Path -Encoding utf8) {
        if (-not $line.StartsWith('{')) { continue }
        try { $e = $line | ConvertFrom-Json -Depth 100 } catch { continue }
        switch ($e.type) {
            'thread.started' { if (-not $r.ThreadId) { $r.ThreadId = $e.thread_id } }
            'turn.completed' { $r.Usage = $e.usage }
            'turn.failed' { $r.TurnFailed = $true; $r.Errors.Add('turn failed: ' + $e.error.message) }
            'error' { $r.Errors.Add("$($e.message)") }
            'item.completed' {
                $item = $e.item
                $r.Work[$item.type] = 1 + [int]$r.Work[$item.type]
                if ($item.type -eq 'command_execution' -and $item.exit_code -ne 0) { $r.FailedCommands++ }
                if ($item.type -eq 'agent_message') { $r.LastMessage = $item.text }
                if ($item.type -eq 'file_change') { foreach ($c in $item.changes) { $r.Files.Add("$($c.kind) $($c.path)") } }
            }
        }
    }
    $r
}

function Stop-ProcessTree([Diagnostics.Process]$Process) {
    # Returns whether the process is gone. taskkill first, then .NET's own tree kill, each with a bounded wait, so a
    # process that will not die cannot hang the script past its time limit.
    if ($Process.HasExited) { return $true }
    & $TaskKill /PID $Process.Id /T /F 2>&1 | Out-Null
    if ($Process.WaitForExit(5000)) { return $true }
    try { $Process.Kill($true) } catch { }
    $Process.WaitForExit(5000)
}

function Get-CodexArgs($Run) {
    $list = [Collections.Generic.List[string]]::new()
    if ($Resume) { $list.AddRange([string[]]@('exec', 'resume', $Resume)) } else { $list.Add('exec') }
    $list.AddRange([string[]]@('--json', '-o', $Run.Answer, '--skip-git-repo-check', '-m', $Model,
            '-c', "model_reasoning_effort=`"$Effort`"", '-c', 'approval_policy="never"'))
    foreach ($name in $McpOff) { $list.AddRange([string[]]@('-c', "mcp_servers.$name.enabled=false")) }
    if ($Run.SchemaFile) { $list.AddRange([string[]]@('--output-schema', $Run.SchemaFile)) }
    if ($Network) { $list.AddRange([string[]]@('-c', 'sandbox_workspace_write.network_access=true')) }
    if ($Resume) {
        # `codex exec resume` has no --sandbox, -C, --add-dir or --color.
        $list.AddRange([string[]]@('-c', "sandbox_mode=`"$Sandbox`""))
    } else {
        $list.AddRange([string[]]@('--sandbox', $Sandbox, '--color', 'never', '-C', $WorkDir))
        foreach ($dir in $AddDirs) { $list.AddRange([string[]]@('--add-dir', $dir)) }
    }
    $list.Add('-')
    , $list.ToArray()
}

function Complete-Run($Run) {
    $ev = Read-CodexEvent $Run.Events
    $notes = [Collections.Generic.List[string]]::new()
    $answer = if (Test-Path -LiteralPath $Run.Answer) { [IO.File]::ReadAllText($Run.Answer).Trim() } else { '' }
    if (-not $answer -and $ev.LastMessage) {
        $answer = "$($ev.LastMessage)".Trim()
        [IO.File]::WriteAllText($Run.Answer, $answer + "`n", $Utf8)
        $notes.Add('Codex wrote no final-message file; the answer shown is its last message from events.jsonl.')
    }
    $codexExit = if ($Run.TimedOut) { $null } else { $Run.Process.ExitCode }
    $end = if ($Run.Process.HasExited) { $Run.Process.ExitTime } else { Get-Date }
    if ($Run.Survived) { $notes.Add("Codex's launcher (PID $($Run.Process.Id)) survived taskkill and a .NET tree kill: end it by hand.") }
    $status = if ($Run.TimedOut) { 'TIMEOUT' } elseif ($codexExit -ne 0 -or $ev.TurnFailed -or -not $answer) { 'FAILED' } else { 'SUCCESS' }
    $result = $null
    if ($status -eq 'SUCCESS' -and $Run.SchemaFile) {
        try {
            $result = $answer | ConvertFrom-Json -Depth 100
            [IO.File]::WriteAllText((Join-Path $Run.Dir 'result.json'), $answer + "`n", $Utf8)
        } catch {
            $status = 'FAILED'
            $notes.Add('The answer is not valid JSON although -Schema was given.')
        }
    }
    if (-not $answer -and -not $Run.TimedOut) { $notes.Add('Codex gave no final answer.') }
    $stderr = @()
    $missingSession = $false
    if (Test-Path -LiteralPath $Run.Stderr) {
        $stderr = @(Get-Content -LiteralPath $Run.Stderr -Encoding utf8 | Where-Object { $_.Trim() } |
                ForEach-Object {
                    # A sub-agent can also report a missing rollout. Check the operation and id on the same full line.
                    if ($Resume -and $_ -match 'thread/resume' -and $_ -match "no rollout found for thread id $([regex]::Escape($Resume))\b") {
                        $missingSession = $true
                    }
                    Limit-Text (Hide-Sensitive $_)
                } | Select-Object -Unique)
    }
    # A resume can fail before thread.started. Use the requested id for recovery only, never for automatic deletion.
    if ($status -ne 'SUCCESS' -and -not $ev.ThreadId -and $Resume -match $Uuid) { $ev.ThreadId = $Resume }
    $hint = switch ($status) {
        'TIMEOUT' {
            if ($ev.ThreadId) { "Stopped after $TimeoutMinutes min. The session is saved: continue it with -Resume $($ev.ThreadId), or narrow the brief." }
            else { "Stopped after $TimeoutMinutes min before the session started; check stderr, then retry or raise -TimeoutMinutes." }
        }
        'FAILED' {
            if ($missingSession) {
                $ev.ThreadId = $null
                'The session may have been deleted after its run. Successful runs delete theirs unless you pass -KeepSession. Start a new run with a full brief.'
            } else { 'Read the error, stderr and note lines; events.jsonl in the saved folder has every step.' }
        }
    }
    [pscustomobject][ordered]@{
        name            = $Run.Name
        status          = $status
        exit_code       = $ExitCodes[$status]
        codex_exit      = $codexExit
        seconds         = [int][Math]::Round(($end - $Run.Process.StartTime).TotalSeconds)
        access          = $Access
        model           = $Model
        effort          = $Effort
        thread_id       = $ev.ThreadId
        session_deleted = $false
        usage           = $ev.Usage
        work            = $ev.Work
        failed_commands = $ev.FailedCommands
        files           = @($ev.Files)
        errors          = @($ev.Errors | ForEach-Object { Limit-Text (Hide-Sensitive $_) } | Select-Object -Unique)
        stderr          = $stderr
        notes           = @($notes)
        hint            = $hint
        protect         = $null
        answer          = $answer
        result          = $result
        out_dir         = $Run.Dir
    }
}

function Save-Summary($S) {
    [IO.File]::WriteAllText((Join-Path $S.out_dir 'summary.json'), ($S | ConvertTo-Json -Depth 10) + "`n", $Utf8)
}

function Format-Protect($P) {
    if (-not $P) { return }
    if (-not $P.changed) { return "protect: unchanged ($($P.repo))" }
    $short = { param($h) if ("$h".Length -ge 7) { "$h".Substring(0, 7) } else { "$h" } }
    $head = if ($P.head_before -ne $P.head_after) { " HEAD $(& $short $P.head_before) -> $(& $short $P.head_after)." } else { '' }
    "protect: CHANGED during the run (by Codex or by someone else working there): $($P.repo).$head"
    foreach ($e in @($P.now) | Select-Object -First 6) { 'protect:   now  ' + ($e -replace '\s\[[^\]]*\]$', '') }
    foreach ($e in @($P.was) | Select-Object -First 6) { 'protect:   was  ' + ($e -replace '\s\[[^\]]*\]$', '') }
}

function Format-Report($S, [switch]$NoProtect) {
    ('codex run: status={0} exit={1} time={2}s access={3} model={4} effort={5}' -f $S.status, $S.exit_code, $S.seconds, $S.access, $S.model, $S.effort)
    if ($S.session_deleted) { 'session: deleted' }
    elseif ($S.thread_id -match $Uuid) {
        "thread: $($S.thread_id)  (continue with -Resume $($S.thread_id))"
        if ($S.status -ne 'SUCCESS' -or -not $KeepSession) { "delete: -DeleteSession $($S.thread_id)" }
    }
    if ($S.usage) {
        $u = $S.usage
        'tokens: input={0} (cached {1}) output={2} reasoning={3}' -f $u.input_tokens, $u.cached_input_tokens, $u.output_tokens, $u.reasoning_output_tokens
    }
    $work = @(foreach ($k in $S.work.Keys) {
            if ($k -in 'agent_message', 'reasoning') { continue }
            if ($k -eq 'command_execution' -and $S.failed_commands) { '{0}={1} ({2} failed)' -f $k, $S.work[$k], $S.failed_commands }
            else { '{0}={1}' -f $k, $S.work[$k] }
        })
    if ($work) { 'work: ' + ($work -join ', ') }
    if ($S.files) {
        $more = if ($S.files.Count -gt 8) { "; ($($S.files.Count - 8) more)" } else { '' }
        'files: ' + ((@($S.files) | Select-Object -First 8) -join '; ') + $more
    }
    if (-not $NoProtect) { Format-Protect $S.protect }
    foreach ($e in @($S.errors) | Select-Object -First 5) { "error: $e" }
    foreach ($e in @($S.stderr) | Select-Object -First 5) { "stderr: $e" }
    if (@($S.stderr).Count -gt 5) { "stderr: ($(@($S.stderr).Count - 5) more lines in stderr.txt)" }
    foreach ($n in $S.notes) { "note: $n" }
    if ($S.hint) { "hint: $($S.hint)" }
    "saved: $($S.out_dir)"
    '----- answer -----'
    if ($S.answer) { $S.answer } else { '(none)' }
}

# ---- arguments: everything that can be wrong is checked before Codex starts
if ($PSBoundParameters.ContainsKey('DeleteSession')) {
    if ($PSBoundParameters.Count -ne 1) { throw 'Use -DeleteSession alone, without a brief or run options.' }
    $ids = $DeleteSession -split '\s*,\s*'
    if (-not $ids.Count) { throw '-DeleteSession needs at least one thread id.' }
    foreach ($id in $ids) {
        if ($id -notmatch $Uuid) { throw 'Every -DeleteSession id must be a UUID.' }
    }
    $launcher = Find-CodexLauncher
    $code = 0
    foreach ($id in $ids) {
        $reason = Remove-CodexSession $id
        if ($reason) {
            "$($id): failed. $reason"
            $code = $ExitCodes.FAILED
        } else { "$($id): deleted" }
    }
    exit $code
}
if ($Prompt -and $PromptFile) { throw 'Give either -Prompt or -PromptFile, not both.' }
if ($PSBoundParameters.ContainsKey('Prompt') -and -not $Prompt.Trim()) { throw '-Prompt is empty.' }
if (-not $Prompt -and -not $PromptFile) { throw 'Give a brief: -PromptFile <file> (preferred) or an inline -Prompt.' }
if ($PSBoundParameters.ContainsKey('Resume') -and -not $Resume.Trim()) { throw '-Resume is empty: pass the thread id from an earlier report.' }
if ($PSBoundParameters.ContainsKey('ProtectRepo') -and -not $ProtectRepo) { throw '-ProtectRepo is empty: a variable that came out empty must not drop the check unnoticed.' }
if ($AddDir -and $Access -ne 'Write') { throw '-AddDir needs -Access Write.' }
if ($Network -and $Access -ne 'Write') { throw '-Network needs -Access Write.' }
if ($AddDir -and $Resume) { throw '-AddDir cannot be combined with -Resume: codex exec resume has no --add-dir.' }
$WorkDir = if ($WorkDir) { (Resolve-Path -LiteralPath $WorkDir).ProviderPath } else { (Get-Location).ProviderPath }
if (-not (Test-Path -LiteralPath $WorkDir -PathType Container)) { throw "-WorkDir is not a folder: $WorkDir" }
$AddDirs = @(foreach ($dir in $AddDir) {
        if (-not $dir) { throw '-AddDir has an empty entry.' }
        (Resolve-Path -LiteralPath $dir).ProviderPath
    })
if ($ProtectRepo) {
    $ProtectRepo = (Resolve-Path -LiteralPath $ProtectRepo).ProviderPath
    try { $null = Invoke-GitText $ProtectRepo @('rev-parse', '--is-inside-work-tree') } catch { throw "-ProtectRepo is not a git checkout: $ProtectRepo" }
    if ($Access -eq 'Write') {
        foreach ($dir in @($WorkDir) + $AddDirs) {
            if ((Test-PathWithin $dir $ProtectRepo) -or (Test-PathWithin $ProtectRepo $dir)) {
                throw "With -Access Write, $dir overlaps -ProtectRepo ($ProtectRepo). Give Codex a separate worktree or folder."
            }
        }
    }
}
if ($OutDir) {
    # Relative to the PowerShell location, not to the process's current directory, which PowerShell does not move.
    $OutDir = $PSCmdlet.GetUnresolvedProviderPathFromPSPath($OutDir)
    if ($ProtectRepo -and (Test-PathWithin $OutDir $ProtectRepo)) {
        throw "-OutDir is inside -ProtectRepo ($ProtectRepo): the run's own files would land in the user's checkout."
    }
}
$briefs = [Collections.Generic.List[object]]::new()
if ($Prompt) { $briefs.Add([pscustomobject]@{ Name = 'prompt'; Text = $Prompt }) }
foreach ($file in $PromptFile) {
    if (-not $file) { throw '-PromptFile has an empty entry.' }
    $full = (Resolve-Path -LiteralPath $file).ProviderPath
    $text = [IO.File]::ReadAllText($full)
    if (-not $text.Trim()) { throw "The brief file is empty: $full" }
    $briefs.Add([pscustomobject]@{ Name = Get-SafeName ([IO.Path]::GetFileNameWithoutExtension($full)); Text = $text })
}
if ($Resume -and $briefs.Count -gt 1) { throw '-Resume continues one session: give one brief.' }
$schemaText = $null
if ($Schema) {
    $schemaText = if ($Schema.TrimStart().StartsWith('{')) { $Schema } else { [IO.File]::ReadAllText((Resolve-Path -LiteralPath $Schema).ProviderPath) }
    try { $parsed = $schemaText | ConvertFrom-Json -Depth 100 } catch { throw "-Schema is not valid JSON: $($_.Exception.Message)" }
    if ($parsed.type -ne 'object') { throw '-Schema needs "type": "object" at its root.' }
}

$launcher = Find-CodexLauncher
if (-not $launcher) {
    if ($Json) { [ordered]@{ status = 'NOT_FOUND'; exit_code = 127; session_deleted = $false } | ConvertTo-Json -Compress }
    else {
        'codex run: status=NOT_FOUND exit=127'
        'hint: install it with `npm install -g @openai/codex`, or set CODEX_EXE to its codex.js or codex.exe.'
    }
    exit 127
}

$Sandbox = if ($Access -eq 'Write') { 'workspace-write' } else { 'read-only' }
$mcpNames = if ($WithMcp) { @() } else { @(Get-McpServerName) }
$McpOff = @($mcpNames | Where-Object { $_ -match '^[A-Za-z0-9_-]+$' })
$mcpLeft = @($mcpNames | Where-Object { $_ -notmatch '^[A-Za-z0-9_-]+$' })

$footer = [Collections.Generic.List[string]]::new()
$footer.AddRange([string[]]@('', '---', 'Run conditions (added by the script that started you):',
        '- You run headless through `codex exec`. Nobody can answer questions or approve anything, so do not ask: make reasonable assumptions and state them in your final answer.',
        '- Your final message is the only text that comes back. Make it complete on its own.'))
if ($Access -eq 'ReadOnly') { $footer.Add('- The sandbox is read-only. Read files and run read-only commands; do not try to change any file.') }
else { $footer.Add("- Change files only under: $((@($WorkDir) + $AddDirs) -join ', '). Do not commit, push, switch branches or change git settings: leave your changes uncommitted for review.") }
if ($ProtectRepo) { $footer.Add("- Never write to $ProtectRepo. It is the user's own checkout, where other people and agents work.") }
$footerText = ($footer -join "`n") + "`n"

$before = if ($ProtectRepo) { Get-RepoState $ProtectRepo }

# ---- run folders
if (-not $OutDir) {
    $runsRoot = Join-Path ([IO.Path]::GetTempPath()) 'codex-runs'
    if (Test-Path -LiteralPath $runsRoot) {
        Get-ChildItem -LiteralPath $runsRoot -Directory |
            Where-Object { $_.Name -match '^\d{8}-\d{6}-[0-9a-f]{6}$' -and $_.LastWriteTime -lt (Get-Date).AddDays(-7) } |
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
    }
    $OutDir = Join-Path $runsRoot ('{0:yyyyMMdd-HHmmss}-{1}' -f (Get-Date), [guid]::NewGuid().ToString('N').Substring(0, 6))
}
$runs = [Collections.Generic.List[object]]::new()
$taken = @{}
foreach ($brief in $briefs) {
    $name = $brief.Name
    $dir = $OutDir
    if ($briefs.Count -gt 1) {
        $n = 1
        while ($taken.ContainsKey($name)) { $n++; $name = "$($brief.Name)-$n" }
        $taken[$name] = $true
        $dir = Join-Path $OutDir $name
    }
    $null = New-Item -ItemType Directory -Path $dir -Force
    foreach ($old in 'response.md', 'events.jsonl', 'stderr.txt', 'result.json', 'summary.json', 'schema.json') {
        # An old answer left in a reused folder would pass for this run's answer, so failing to delete it is an error.
        $path = Join-Path $dir $old
        if (Test-Path -LiteralPath $path) { Remove-Item -LiteralPath $path -Force }
    }
    $run = [pscustomobject]@{
        Name = $name; Dir = $dir; PromptPath = Join-Path $dir 'prompt.md'; Events = Join-Path $dir 'events.jsonl'
        Stderr = Join-Path $dir 'stderr.txt'; Answer = Join-Path $dir 'response.md'; SchemaFile = $null
        Process = $null; TimedOut = $false; Survived = $false
    }
    [IO.File]::WriteAllText($run.PromptPath, $brief.Text.TrimEnd() + "`n" + $footerText, $Utf8)
    if ($schemaText) {
        $run.SchemaFile = Join-Path $dir 'schema.json'
        [IO.File]::WriteAllText($run.SchemaFile, $schemaText, $Utf8)
    }
    $runs.Add($run)
}

# ---- run
$deadline = [DateTime]::UtcNow.AddMinutes($TimeoutMinutes)
try {
    foreach ($run in $runs) {
        $argLine = (@($launcher.Prefix) + (Get-CodexArgs $run) | ForEach-Object { ConvertTo-Win32Arg $_ }) -join ' '
        $run.Process = Start-Process -FilePath $launcher.File -ArgumentList $argLine -WorkingDirectory $WorkDir -WindowStyle Hidden -PassThru `
            -RedirectStandardInput $run.PromptPath -RedirectStandardOutput $run.Events -RedirectStandardError $run.Stderr
        $null = $run.Process.Handle
    }
    foreach ($run in $runs) {
        $left = [int][Math]::Min([int]::MaxValue, [Math]::Max(0, ($deadline - [DateTime]::UtcNow).TotalMilliseconds))
        if (-not $run.Process.WaitForExit($left)) {
            $run.TimedOut = $true
            $run.Survived = -not (Stop-ProcessTree $run.Process)
        }
    }
} finally {
    # Ctrl+C, a stopped pipeline or an error here must not leave Codex running, using quota or changing files.
    foreach ($run in $runs) {
        if ($run.Process -and -not $run.Process.HasExited) { $run.Survived = -not (Stop-ProcessTree $run.Process) }
    }
}

# ---- report
$protect = if ($ProtectRepo) { Compare-RepoState $before (Get-RepoState $ProtectRepo) }
$summaries = @(foreach ($run in $runs) { Complete-Run $run })
foreach ($s in $summaries) {
    $s.protect = $protect
    if ($mcpLeft) { $s.notes += "MCP servers whose names cannot be turned off from the command line stayed on: $($mcpLeft -join ', ')." }
    # Save a complete run before deleting its session, then record how cleanup went.
    Save-Summary $s
    if ($s.status -eq 'SUCCESS' -and -not $KeepSession) {
        $reason = Remove-CodexSession $s.thread_id
        if ($reason) { $s.notes += "Session is still saved. $reason" }
        else { $s.session_deleted = $true }
        Save-Summary $s
    }
}
$code = @($summaries.exit_code | Sort-Object { [Math]::Abs($_) } -Descending)[0]
if ($Json) {
    if ($summaries.Count -eq 1) { $summaries[0] | ConvertTo-Json -Depth 10 -Compress }
    else { [ordered]@{ exit_code = $code; protect = $protect; runs = $summaries } | ConvertTo-Json -Depth 10 -Compress }
} elseif ($summaries.Count -eq 1) {
    Format-Report $summaries[0]
} else {
    'codex batch: ' + (($summaries | ForEach-Object { '{0} exit={1} {2}s' -f $_.name, $_.exit_code, $_.seconds }) -join '; ')
    Format-Protect $protect
    foreach ($s in $summaries) { "===== $($s.name) ====="; Format-Report $s -NoProtect }
}
exit $code
