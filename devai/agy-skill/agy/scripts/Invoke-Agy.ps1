#requires -Version 7.2
<#
.SYNOPSIS
    Run headless agy (Google Antigravity CLI) turns and print a short report followed by each answer.

.DESCRIPTION
    Each prompt goes to agy on stdin as UTF-8, so neither its length nor its quoting is limited by the command line.
    Several -PromptFile briefs run at the same time, each as its own agy process with its own output folder.

    -Access decides what agy may do. It is always set explicitly, because agy's own default for headless runs
    (Auto mode) edits files without asking, even outside its workspace when they sit in a git repository.
      ReadOnly  Read and search files. File writes, edits and terminal commands are denied by rule, so a refused
                action comes back to agy as an error and the turn still finishes. This is the default.
      Edit      agy's file tools may create and edit files (accept-edits mode). Terminal commands are denied.
      Auto      agy's Auto mode with its terminal sandbox (--sandbox): file edits plus terminal commands; a second
                model reviews commands that would leave the sandbox. For a disposable folder or a separate git
                worktree only.
    -ProtectDir adds deny rules for agy's file tools under folders that must not change. The rules do not cover
    what a terminal command writes in Auto mode, so check those folders afterwards.

    Each run keeps prompt.md, result.json (agy's raw JSON), response.md and stderr.txt in its output folder.
    Without -OutDir that folder is under %TEMP%\agy-runs, where folders over a week old are deleted at the next run.
    An error, Ctrl+C or a stopped pipeline ends any agy process still running.
    Exit code: agy's own (0 finished, 1 startup error, 2 bad arguments, 3 model or API failure or the
    -TimeoutMinutes limit), 124 when the hard limit killed agy, 127 when agy cannot be found. With several
    briefs, the highest of their exit codes. The script's own checks (a missing file or folder, an empty brief or
    conversation id) throw before any agy process starts.

.EXAMPLE
    & .\Invoke-Agy.ps1 -WorkDir D:\repo -PromptFile $env:TEMP\brief.md

.EXAMPLE
    & .\Invoke-Agy.ps1 -WorkDir D:\repo -PromptFile $env:TEMP\review-runtime.md, $env:TEMP\review-tests.md

.EXAMPLE
    & .\Invoke-Agy.ps1 'List the exported functions in src\app.ts.' -WorkDir D:\repo
#>
[CmdletBinding(DefaultParameterSetName = 'Text')]
param(
    [Parameter(ParameterSetName = 'Text', Mandatory, Position = 0)]
    [string]$Prompt,

    # One or more brief files. Several run in parallel, one agy process each.
    [Parameter(ParameterSetName = 'File', Mandatory)]
    [string[]]$PromptFile,

    # agy's workspace: the folder it starts in and treats as the project.
    [string]$WorkDir = (Get-Location).ProviderPath,

    [ValidateSet('ReadOnly', 'Edit', 'Auto')]
    [string]$Access = 'ReadOnly',

    # Extra folders to add to agy's workspace, for example one holding a diff you prepared.
    [string[]]$AddDir = @(),

    # Existing folders agy's file tools must not write or edit (Edit and Auto). ReadOnly denies all writes already
    # and ignores this.
    [string[]]$ProtectDir = @(),

    [string]$Model = 'gemini-4-neon-xhigh',

    # A JSON schema, inline (starting with "{") or a file path. The root must be "type": "object".
    [string]$Schema,

    # Continue an earlier run: the conversation id from its report. Only with a single prompt.
    [string]$Conversation,

    # agy stops the turn and returns what it has after this long (exit 3). The hard kill comes 3 minutes later.
    [ValidateRange(1, 240)]
    [int]$TimeoutMinutes = 20,

    # Output folder of a single run, or the parent of one subfolder per brief when there are several.
    [string]$OutDir,

    # Print agy's JSON result instead of the report: one line, or one "<label><TAB><json>" line per brief. When
    # agy printed no JSON, an object with exit_code, stdout and stderr stands in for it.
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
$utf8 = [Text.UTF8Encoding]::new($false)
# A shell that reads this script's output as UTF-8 (Git Bash, for one) would otherwise get the console code page.
if ([Console]::IsOutputRedirected -and [Console]::OutputEncoding.CodePage -ne 65001) {
    [Console]::OutputEncoding = $utf8
}

function Get-Field($Object, [string]$Name) {
    if ($null -ne $Object -and $Object.PSObject.Properties[$Name]) { $Object.PSObject.Properties[$Name].Value }
}

function Find-Agy {
    if ($env:AGY_EXE -and (Test-Path -LiteralPath $env:AGY_EXE -PathType Leaf)) { return $env:AGY_EXE }
    $command = Get-Command agy -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) { return $command.Source }
    $default = Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe'
    if (Test-Path -LiteralPath $default -PathType Leaf) { return $default }
}

$agy = Find-Agy
if (-not $agy) {
    Write-Output 'agy was not found on PATH or in %LOCALAPPDATA%\agy\bin. Set AGY_EXE to its full path.'
    exit 127
}

# --- What to run -------------------------------------------------------------------------------------------
$runs = [Collections.Generic.List[object]]::new()
if ($PSCmdlet.ParameterSetName -eq 'File') {
    $labels = @{}
    foreach ($file in $PromptFile) {
        $path = (Resolve-Path -LiteralPath $file).ProviderPath
        $base = [IO.Path]::GetFileNameWithoutExtension($path) -replace '[^\w.-]', '_'
        # Each label names an output folder, so it must be unique: review.md, review-2.md and sub\review.md all occur.
        $label = $base
        for ($n = 2; $labels.ContainsKey($label); $n++) { $label = "$base-$n" }
        $labels[$label] = $true
        $runs.Add([pscustomobject]@{ Label = $label; Text = [IO.File]::ReadAllText($path) })
    }
} else {
    $runs.Add([pscustomobject]@{ Label = 'prompt'; Text = $Prompt })
}
foreach ($run in $runs) {
    if ([string]::IsNullOrWhiteSpace($run.Text)) { throw "The prompt '$($run.Label)' is empty." }
}
# Left out, an empty id would quietly start a new conversation without the earlier context.
if ($PSBoundParameters.ContainsKey('Conversation') -and [string]::IsNullOrWhiteSpace($Conversation)) {
    throw '-Conversation is empty. Pass the id from an earlier report, or leave the parameter out for a new conversation.'
}
if ($Conversation -and $runs.Count -gt 1) { throw '-Conversation continues one conversation; give a single prompt.' }

$work = (Resolve-Path -LiteralPath $WorkDir).ProviderPath
if (-not (Test-Path -LiteralPath $work -PathType Container)) { throw "WorkDir is not a folder: $work" }
$extraDirs = @(foreach ($dir in $AddDir) {
    if ($dir) { (Resolve-Path -LiteralPath $dir).ProviderPath }
})

# A folder rule needs the trailing separator to cover everything below it; "folder\*" stops at one level.
# Resolve against the PowerShell location like the other paths: .NET's GetFullPath would use the process
# directory, which Set-Location does not change. A folder that does not exist is most likely a typo, and the
# folder meant would then go unprotected.
$protected = @(if ($Access -ne 'ReadOnly') {
    foreach ($dir in $ProtectDir) {
        if (-not $dir) { continue }
        $full = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($dir)
        if (-not (Test-Path -LiteralPath $full -PathType Container)) { throw "ProtectDir is not a folder: $full" }
        $full.TrimEnd('\', '/') + '\'
    }
})
foreach ($folder in $protected) {
    if (($work.TrimEnd('\') + '\').StartsWith($folder, [StringComparison]::OrdinalIgnoreCase)) {
        throw "WorkDir $work is inside the protected folder $folder, so agy could not change anything there."
    }
}

# --- agy arguments, shared by every run --------------------------------------------------------------------
$deny = [Collections.Generic.List[string]]::new()
$settings = [ordered]@{}
$modeArgs = @()
switch ($Access) {
    'ReadOnly' {
        # The Default agent mode would let file tools write inside the workspace, so the rules do the work.
        $settings.agentMode = ''
        $deny.AddRange([string[]]@('write_file(*)', 'edit_file(*)', 'command(*)'))
    }
    'Edit' {
        $modeArgs = @('--mode', 'accept-edits')
        $deny.Add('command(*)')
    }
    'Auto' {
        # In testing, Auto mode ran its commands in the terminal sandbox even with the saved enableTerminalSandbox
        # off. The flag asks for the sandbox outright instead of relying on that.
        $modeArgs = @('--mode', 'auto', '--sandbox')
    }
}
foreach ($folder in $protected) {
    $deny.Add("write_file($folder)")
    $deny.Add("edit_file($folder)")
}
if ($deny.Count) { $settings.permissions = [ordered]@{ deny = $deny.ToArray() } }

$argv = [Collections.Generic.List[string]]::new()
$argv.AddRange([string[]]@('--model', $Model, '--output-format', 'json', '--disable-slash-commands',
    '--print-timeout', "$($TimeoutMinutes)m"))
if ($settings.Count) { $argv.AddRange([string[]]@('--settings', ($settings | ConvertTo-Json -Compress -Depth 5))) }
if ($modeArgs) { $argv.AddRange([string[]]$modeArgs) }
foreach ($dir in $extraDirs) { $argv.AddRange([string[]]@('--add-dir', $dir)) }
if ($Schema) {
    # Inline JSON starts with "{"; anything else is a file. Passing JSON to Test-Path could fail on its quotes.
    $schemaArg = if ($Schema.TrimStart().StartsWith('{')) { $Schema } else { (Resolve-Path -LiteralPath $Schema).ProviderPath }
    $argv.AddRange([string[]]@('--json-schema', $schemaArg))
}
if ($Conversation) { $argv.AddRange([string[]]@('--conversation', $Conversation)) }

# --- Output folders ----------------------------------------------------------------------------------------
if (-not $OutDir) {
    $runsRoot = Join-Path ([IO.Path]::GetTempPath()) 'agy-runs'
    # A folder per run builds up, so folders from more than a week ago go. Only names this script gives are touched,
    # and only when the folder has not changed since either; one still open is skipped.
    $cutoff = (Get-Date).AddDays(-7)
    foreach ($old in @(Get-ChildItem -LiteralPath $runsRoot -Directory -ErrorAction SilentlyContinue)) {
        $named = [datetime]::MinValue
        if ($old.Name -match '^(\d{8}-\d{6})-[0-9a-f]{6}$' -and
            [datetime]::TryParseExact($Matches[1], 'yyyyMMdd-HHmmss', $null, 'None', [ref]$named) -and
            $named -lt $cutoff -and $old.LastWriteTime -lt $cutoff) {
            try { Remove-Item -LiteralPath $old.FullName -Recurse -Force -ErrorAction Stop } catch { }
        }
    }
    $OutDir = Join-Path $runsRoot ((Get-Date -Format 'yyyyMMdd-HHmmss') + '-' + [guid]::NewGuid().ToString('N').Substring(0, 6))
}
foreach ($run in $runs) {
    $folder = if ($runs.Count -eq 1) { $OutDir } else { Join-Path $OutDir $run.Label }
    $null = New-Item -ItemType Directory -Force -Path $folder
    $run | Add-Member -NotePropertyName OutDir -NotePropertyValue (Resolve-Path -LiteralPath $folder).ProviderPath
    [IO.File]::WriteAllText((Join-Path $run.OutDir 'prompt.md'), $run.Text, $utf8)
}

# --- Start every run, then collect them --------------------------------------------------------------------
$clock = [Diagnostics.Stopwatch]::StartNew()
try {
    foreach ($run in $runs) {
        $psi = [Diagnostics.ProcessStartInfo]::new($agy)
        foreach ($arg in $argv) { $psi.ArgumentList.Add($arg) }
        $psi.WorkingDirectory = $work
        $psi.UseShellExecute = $false
        $psi.RedirectStandardInput = $true
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.StandardInputEncoding = $utf8
        $psi.StandardOutputEncoding = $utf8
        $psi.StandardErrorEncoding = $utf8
        $run | Add-Member -NotePropertyName Process -NotePropertyValue ([Diagnostics.Process]::Start($psi))
        $run | Add-Member -NotePropertyMembers @{
            Stdout = $run.Process.StandardOutput.ReadToEndAsync()
            Stderr = $run.Process.StandardError.ReadToEndAsync()
        }
        try {
            $run.Process.StandardInput.Write($run.Text)
            $run.Process.StandardInput.Close()
        } catch [IO.IOException] {
            # agy exited before reading the prompt, usually over a bad argument; its stderr says why.
        }
    }

    $deadline = [DateTime]::UtcNow.AddMinutes($TimeoutMinutes + 3)
    foreach ($run in $runs) {
        # Waiting in short steps lets Ctrl+C or a stopped pipeline take effect at once; one long wait would hold
        # them back until agy finished.
        $killed = $false
        while (-not $run.Process.WaitForExit(500)) {
            if ([DateTime]::UtcNow -ge $deadline) { $run.Process.Kill($true); $killed = $true; break }
        }
        $run.Process.WaitForExit()
        $stdout = $run.Stdout.GetAwaiter().GetResult()
        $stderr = $run.Stderr.GetAwaiter().GetResult()
        $result = $null
        if ($stdout.Trim()) {
            try { $result = $stdout | ConvertFrom-Json -Depth 64 } catch { }
        }
        $structured = Get-Field $result 'structured_output'
        $answer = if ($null -ne $structured) { $structured | ConvertTo-Json -Depth 64 } else { [string](Get-Field $result 'response') }
        [IO.File]::WriteAllText((Join-Path $run.OutDir 'result.json'), $stdout, $utf8)
        [IO.File]::WriteAllText((Join-Path $run.OutDir 'stderr.txt'), $stderr, $utf8)
        [IO.File]::WriteAllText((Join-Path $run.OutDir 'response.md'), $answer, $utf8)
        $run | Add-Member -NotePropertyMembers @{
            Killed = $killed
            ExitCode = if ($killed) { 124 } else { $run.Process.ExitCode }
            Seconds = [math]::Round(($run.Process.ExitTime - $run.Process.StartTime).TotalSeconds)
            RawStdout = $stdout
            RawStderr = $stderr
            Result = $result
            Answer = $answer
        }
    }
} finally {
    # After an error, Ctrl+C or a stopped pipeline, an agy still running would go on using quota and, with Edit or
    # Auto, changing files with nobody reading its answer. End it with its child processes; release every handle.
    foreach ($run in $runs) {
        $member = $run.PSObject.Properties['Process']
        if (-not $member) { continue }
        try {
            if (-not $member.Value.HasExited) { $member.Value.Kill($true); $null = $member.Value.WaitForExit(5000) }
        } catch { }
        $member.Value.Dispose()
    }
}

# --- Reports -----------------------------------------------------------------------------------------------
function Format-Report($Run) {
    $result = $Run.Result
    $status = Get-Field $result 'status'
    $lines = [Collections.Generic.List[string]]::new()
    $lines.Add("agy run: status=$(if ($status) { $status } else { 'none' }) exit=$($Run.ExitCode) time=$($Run.Seconds)s access=$Access model=$Model")
    $conversationId = Get-Field $result 'conversation_id'
    if ($conversationId) { $lines.Add("conversation: $conversationId  (follow up with -Conversation $conversationId)") }
    $usage = Get-Field $result 'usage'
    if ($usage) {
        $lines.Add("tokens: input=$(Get-Field $usage 'input_tokens') output=$(Get-Field $usage 'output_tokens') thinking=$(Get-Field $usage 'thinking_tokens')")
    }
    $finished = Get-Field $result 'finished_reason'
    if ($finished) { $lines.Add("finished_reason: $finished") }
    $errorText = Get-Field $result 'error'
    if ($errorText) { $lines.Add('error: ' + (($errorText -split "`r?`n")[0])) }
    $denied = @(Get-Field $result 'denied_actions' | Where-Object { $null -ne $_ })
    if ($denied) {
        $names = $denied | ForEach-Object { '{0} ({1})' -f (Get-Field $_ 'action'), (Get-Field $_ 'display_name') }
        $lines.Add("denied: $($names -join ', ')")
    }
    $lines.Add("saved: $($Run.OutDir)")
    # Notices worth seeing: agy's error lines, timeouts and permission messages. The full text is in stderr.txt.
    $notices = @($Run.RawStderr -split "`r?`n" | Where-Object {
        $_ -match '^(AGY_ERROR|error:|\[agy\]|jetski:|warning)' -or $_ -match 'quota|RESOURCE_EXHAUSTED|not signed in'
    } | Select-Object -First 4)
    if ($notices) { $lines.Add('stderr: ' + ($notices -join ' | ')) }
    if ($Run.Killed) {
        $lines.Add("hint: agy did not exit within $($TimeoutMinutes + 3) minutes and was killed; nothing usable came back.")
    } elseif ($Run.ExitCode -eq 3 -and $Run.RawStderr -match 'RESOURCE_EXHAUSTED|quota') {
        $lines.Add('hint: this looks like an exhausted quota. Check with: agy usage')
    } elseif (-not $result -and $Run.ExitCode -ne 0) {
        $lines.Add('hint: agy rejected the run before starting a turn; see stderr above or in stderr.txt.')
    } elseif ($Run.ExitCode -eq 0 -and -not $Run.Answer.Trim()) {
        $lines.Add('hint: agy finished without an answer, usually after an action it was not allowed to take. Rephrase the brief so it does not need that action, or choose another -Access.')
    }
    $lines.Add('----- answer -----')
    $lines.Add($Run.Answer.TrimEnd())
    $lines -join [Environment]::NewLine
}

$exitCode = [int]($runs | Measure-Object -Property ExitCode -Maximum).Maximum
if ($Json) {
    foreach ($run in $runs) {
        # agy prints its result as one line of JSON. Without one (agy refused the arguments, or was killed), say what
        # came back, still as one line of JSON, so a parser never meets plain text.
        $raw = if ($null -ne $run.Result) { $run.RawStdout.Trim() -replace '\r?\n', ' ' } else {
            [ordered]@{ exit_code = $run.ExitCode; stdout = $run.RawStdout.Trim(); stderr = $run.RawStderr.Trim() } |
                ConvertTo-Json -Compress
        }
        if ($runs.Count -eq 1) { Write-Output $raw } else { Write-Output "$($run.Label)`t$raw" }
    }
    exit $exitCode
}
$blocks = foreach ($run in $runs) {
    $report = Format-Report $run
    if ($runs.Count -gt 1) { "===== $($run.Label) =====" + [Environment]::NewLine + $report } else { $report }
}
if ($runs.Count -gt 1) {
    $summary = ($runs | ForEach-Object { "$($_.Label)=exit $($_.ExitCode), $($_.Seconds)s" }) -join '; '
    $blocks = @("agy batch: $($runs.Count) runs in parallel, $([math]::Round($clock.Elapsed.TotalSeconds))s in all ($summary)") + $blocks
}
Write-Output ($blocks -join ([Environment]::NewLine + [Environment]::NewLine))
exit $exitCode
