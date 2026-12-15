#requires -Version 7.2
<#
.SYNOPSIS
    Run headless agy (Google Antigravity CLI) turns and print a short report followed by each answer.

.DESCRIPTION
    Each prompt goes to agy on stdin as UTF-8, so neither its length nor its quoting is limited by the command line.
    Several -PromptFile briefs run at the same time, each as its own agy process with its own output folder.

    -Access decides what agy may do. It is always set explicitly: left to itself, agy uses the mode saved in its
    settings, which can be Auto (it was on the machine this was written on), and Auto edits files without asking,
    even outside its workspace when they sit in a git repository.
      ReadOnly  Read and search files. File writes, edits and terminal commands are denied by rule, so a refused
                action comes back to agy as an error and the turn still finishes. This is the default.
      Edit      agy's file tools may create and edit files (accept-edits mode). Terminal commands are denied.
      Auto      agy's Auto mode with its terminal sandbox (--sandbox): file edits plus terminal commands; a second
                model reviews commands that would leave the sandbox. For a disposable folder or a separate git
                worktree only.
    -ProtectDir adds deny rules for agy's file tools under folders that must not change (Edit and Auto; ReadOnly
    ignores it). The rules do not cover what a terminal command writes in Auto mode, so check those folders
    afterwards. An empty entry is an error, so a variable that came out empty cannot drop the protection unnoticed.

    Each run keeps prompt.md, result.json (agy's raw JSON), response.md and stderr.txt in its output folder.
    Without -OutDir that folder is under %TEMP%\agy-runs, where folders over a week old are deleted at the next run.
    An error, Ctrl+C or a stopped pipeline ends any agy process still running. A run whose output a process agy
    started keeps open is collected 5 seconds after agy exits.
    Exit code: agy's own (0 finished, 1 startup error, 2 bad arguments, 3 model or API failure or the
    -TimeoutMinutes limit), 124 when the hard limit killed agy, 127 when agy cannot be found. With several
    briefs, the code furthest from 0, so a crash (a negative code) is not hidden behind a success. The script's own
    checks (a missing file or folder, an empty brief or conversation id, an empty -ProtectDir entry with Edit or
    Auto) throw before any agy process starts.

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

    # Existing folders agy's file tools must not write or edit (Edit and Auto), where an empty entry is an error.
    # ReadOnly denies all writes already and ignores this.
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
    # agy printed no result, or was not found, an object with exit_code, stdout and stderr stands in for it.
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
$utf8 = [Text.UTF8Encoding]::new($false)
# A shell that reads this script's output as UTF-8 (Git Bash, for one) would otherwise get the console code page.
if ([Console]::IsOutputRedirected -and [Console]::OutputEncoding.CodePage -ne 65001) {
    [Console]::OutputEncoding = $utf8
}

function Get-Field($Object, [string]$Name) {
    if ($Object -is [Collections.IDictionary]) { if ($Object.Contains($Name)) { $Object[$Name] } }
    elseif ($null -ne $Object -and $Object.PSObject.Properties[$Name]) { $Object.PSObject.Properties[$Name].Value }
}

# One JSON object as a hashtable; nothing for anything else (no text, plain text, a bare value or an array).
# Hashtables keep keys that differ only in case, which PowerShell objects refuse.
function ConvertFrom-JsonObject([string]$Text) {
    if (-not $Text.Trim()) { return }
    try { $value = ConvertFrom-Json -InputObject $Text -AsHashtable -NoEnumerate } catch { return }
    if ($value -is [Collections.IDictionary]) { $value }
}

# agy's result: a JSON object with agy's status and conversation_id (both present even when agy fails at the start).
# An object some other process printed is not one.
function ConvertFrom-AgyResult([string]$Text) {
    $value = ConvertFrom-JsonObject $Text
    if ($null -ne $value -and $value.Contains('status') -and $value.Contains('conversation_id')) { $value }
}

function Find-Agy {
    if ($env:AGY_EXE -and (Test-Path -LiteralPath $env:AGY_EXE -PathType Leaf)) { return $env:AGY_EXE }
    $command = Get-Command agy -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) { return $command.Source }
    $default = Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe'
    if (Test-Path -LiteralPath $default -PathType Leaf) { return $default }
}

# --- What to run -------------------------------------------------------------------------------------------
$runs = [Collections.Generic.List[object]]::new()
if ($PSCmdlet.ParameterSetName -eq 'File') {
    $labels = @{}
    foreach ($file in $PromptFile) {
        $path = (Resolve-Path -LiteralPath $file).ProviderPath
        # Windows drops trailing dots from folder names: "review." would share review's folder, and ".." is the
        # folder above the output folder.
        $base = ([IO.Path]::GetFileNameWithoutExtension($path) -replace '[^\w.-]', '_').TrimEnd('.')
        if (-not $base) { $base = 'brief' }
        # Each label names an output folder, so it must be unique: review.md, review-2.md and sub\review.md all occur.
        # The table ignores case, as Windows does for folder names.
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
# An empty entry is most likely a variable that came out empty; skipping it would drop the protection unnoticed.
# ReadOnly ignores -ProtectDir altogether.
if ($Access -ne 'ReadOnly' -and $PSBoundParameters.ContainsKey('ProtectDir') -and
    (@($ProtectDir).Count -eq 0 -or @($ProtectDir | Where-Object { [string]::IsNullOrWhiteSpace($_) }).Count)) {
    throw '-ProtectDir has an empty entry, most likely a variable that came out empty. Give the folder, or leave -ProtectDir out.'
}

$agy = Find-Agy
if (-not $agy) {
    $message = 'agy was not found on PATH or in %LOCALAPPDATA%\agy\bin. Set AGY_EXE to its full path.'
    if ($Json) {
        # Still JSON, one line per brief, as for a run that printed none.
        $raw = [ordered]@{ exit_code = 127; stdout = ''; stderr = $message } | ConvertTo-Json -Compress
        foreach ($run in $runs) { if ($runs.Count -eq 1) { Write-Output $raw } else { Write-Output "$($run.Label)`t$raw" } }
    } else {
        # The same lines as any report, in one text as any report comes, so a caller reading status= and exit=, or a
        # batch's blocks, finds them.
        $nl = [Environment]::NewLine
        $report = "agy run: status=none exit=127 time=0s access=$Access model=$Model" + $nl + "hint: $message"
        if ($runs.Count -gt 1) {
            $blocks = @("agy batch: $($runs.Count) runs in parallel, 0s in all ($(($runs | ForEach-Object { "$($_.Label)=exit 127, 0s" }) -join '; '))") +
                @($runs | ForEach-Object { "===== $($_.Label) =====" + $nl + $report })
            $report = $blocks -join ($nl + $nl)
        }
        Write-Output $report
    }
    exit 127
}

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
# agy's stdout and stderr are read in pieces as they arrive. They normally end the moment agy exits, but a process
# agy started can inherit a pipe and keep it open long after; waiting for that end would hold the run up as long.
# Everything agy printed has arrived by the time it exits, so a short wait after the exit is enough.
$pipeGraceMs = 5000
function New-PipeReader([IO.StreamReader]$Reader) {
    $pipe = [pscustomobject]@{ Reader = $Reader; Buffer = [char[]]::new(65536); Text = [Text.StringBuilder]::new(); Pending = $null; Ended = $false }
    $pipe.Pending = $Reader.ReadAsync($pipe.Buffer, 0, $pipe.Buffer.Length)
    $pipe
}
# Takes in what has arrived, without waiting, and at most 16 pieces at a time: output that keeps coming must not hold
# up the other runs, the hard limit or Ctrl+C. A failed read ends the stream like its end does.
function Receive-Pipe($Pipe) {
    for ($pieces = 0; $pieces -lt 16 -and -not $Pipe.Ended -and $Pipe.Pending.IsCompleted; $pieces++) {
        $count = 0
        try { $count = $Pipe.Pending.GetAwaiter().GetResult() } catch { }
        if ($count -le 0) { $Pipe.Ended = $true; break }
        $null = $Pipe.Text.Append($Pipe.Buffer, 0, $count)
        $Pipe.Pending = $Pipe.Reader.ReadAsync($Pipe.Buffer, 0, $Pipe.Buffer.Length)
    }
}

# Collects a run that has ended: what it printed is kept in its folder, and the answer picked out.
function Complete-Run($Run) {
    Receive-Pipe $Run.Out
    Receive-Pipe $Run.Err
    $stdout = $Run.Out.Text.ToString()
    $stderr = $Run.Err.Text.ToString()
    # agy prints its result as one line of JSON. A process agy started can write to the same output (see $pipeGraceMs),
    # so when the whole text is not agy's result, it is looked for among the rest: the last one, on the lines that
    # mention both of its keys. Text that process wrote without a line end can stand in front of it, so each place on
    # the line where an object starts is tried, up to the end of the line, whatever key comes first.
    $resultText = $stdout
    $result = ConvertFrom-AgyResult $stdout
    if ($null -eq $result) {
        foreach ($line in $stdout -split '\r?\n') {
            if (-not ($line.Contains('"status"') -and $line.Contains('"conversation_id"'))) { continue }
            foreach ($start in [regex]::Matches($line, '\{\s*"')) {
                $text = $line.Substring($start.Index)
                $found = ConvertFrom-AgyResult $text
                if ($null -ne $found) { $result = $found; $resultText = $text; break }
            }
        }
    }
    $answer = Get-Field $result 'response'
    if ($null -ne (Get-Field $result 'structured_output')) {
        # agy's own text of the object. Converting the PowerShell object back would change values: a time with an
        # offset turns into local time, and long decimals are rounded.
        try {
            $doc = [Text.Json.JsonDocument]::Parse($resultText, [Text.Json.JsonDocumentOptions]@{ MaxDepth = 1024 })
            try { $answer = $doc.RootElement.GetProperty('structured_output').GetRawText() } finally { $doc.Dispose() }
        } catch {
            $answer = Get-Field $result 'structured_output' | ConvertTo-Json -Depth 100
        }
    }
    # No result (agy refused its arguments, crashed or was killed) leaves no answer, which is an empty one.
    $answer = if ($null -eq $answer) { '' } else { [string]$answer }
    [IO.File]::WriteAllText((Join-Path $Run.OutDir 'result.json'), $stdout, $utf8)
    [IO.File]::WriteAllText((Join-Path $Run.OutDir 'stderr.txt'), $stderr, $utf8)
    [IO.File]::WriteAllText((Join-Path $Run.OutDir 'response.md'), $answer, $utf8)
    # Killed only when the kill ended it (exit code -1): agy can exit on its own a moment before, with its result.
    $Run.Killed = $Run.Killed -and $Run.Process.ExitCode -eq -1
    $Run | Add-Member -NotePropertyMembers @{
        ExitCode = if ($Run.Killed) { 124 } else { $Run.Process.ExitCode }
        Seconds = [math]::Round($Run.Clock.Elapsed.TotalSeconds)
        Held = -not ($Run.Out.Ended -and $Run.Err.Ended)
        ResultText = $resultText
        RawStdout = $stdout
        RawStderr = $stderr
        Result = $result
        Answer = $answer
    }
}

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
        $bytes = $utf8.GetBytes($run.Text)
        $run | Add-Member -NotePropertyMembers @{
            Clock = [Diagnostics.Stopwatch]::StartNew()
            Exited = $run.Process.WaitForExitAsync()
            Out = New-PipeReader $run.Process.StandardOutput
            Err = New-PipeReader $run.Process.StandardError
            # The prompt goes in the background. Written here, a brief larger than the pipe buffer (about 4 KB) would
            # hold the script until agy read it, delaying the next run's start, Ctrl+C and the hard limit.
            StdinWrite = $run.Process.StandardInput.BaseStream.WriteAsync($bytes, 0, $bytes.Length)
            StdinOpen = $true
            ExitSeen = $null
            Killed = $false
            KillAsked = $null
            Done = $false
        }
    }

    # Each pass closes the input of runs whose prompt has gone through (agy starts at the end of its input), takes in
    # their output, collects the runs that ended and, at the hard limit, kills those still going. The limit is kept
    # by a stopwatch, which a change of the system clock does not move.
    $limit = [TimeSpan]::FromMinutes($TimeoutMinutes + 3)
    while ($true) {
        $waiting = @($runs | Where-Object { -not $_.Done })
        if (-not $waiting) { break }
        foreach ($run in $waiting) {
            if ($run.StdinOpen -and $run.StdinWrite.IsCompleted) {
                # A failed write means agy exited before reading the prompt, usually over a bad argument; its stderr
                # says why.
                try { $run.Process.StandardInput.Close() } catch { }
                $run.StdinOpen = $false
            }
            Receive-Pipe $run.Out
            Receive-Pipe $run.Err
            if ($run.Process.HasExited) {
                if ($null -eq $run.ExitSeen) { $run.Clock.Stop(); $run.ExitSeen = [Diagnostics.Stopwatch]::StartNew() }
                if (($run.Out.Ended -and $run.Err.Ended) -or $run.ExitSeen.ElapsedMilliseconds -ge $pipeGraceMs) {
                    Complete-Run $run
                    $run.Done = $true
                }
            } elseif ($clock.Elapsed -ge $limit -and ($null -eq $run.KillAsked -or $run.KillAsked.ElapsedMilliseconds -ge 1000)) {
                # Asked again each second until agy is gone, in case a kill fails or takes a while.
                try { $run.Process.Kill($true) } catch { }
                $run.Killed = $true
                $run.KillAsked = [Diagnostics.Stopwatch]::StartNew()
            }
        }
        # Wait for the next exit, output or written prompt, 200 ms at the most, so that Ctrl+C or a stopped pipeline
        # takes effect at once. A read that has already completed (more output waiting than one pass takes in) ends
        # the wait at once.
        $pending = [Collections.Generic.List[Threading.Tasks.Task]]::new()
        foreach ($run in $runs) {
            if ($run.Done) { continue }
            if (-not $run.Exited.IsCompleted) { $pending.Add($run.Exited) }
            foreach ($pipe in $run.Out, $run.Err) { if (-not $pipe.Ended) { $pending.Add($pipe.Pending) } }
            if ($run.StdinOpen) { $pending.Add($run.StdinWrite) }
        }
        if ($pending.Count) { $null = [Threading.Tasks.Task]::WaitAny($pending.ToArray(), 200) } else { Start-Sleep -Milliseconds 50 }
    }
} finally {
    # After an error, Ctrl+C or a stopped pipeline, an agy still running would go on using quota and, with Edit or
    # Auto, changing files with nobody reading its answer: end each with its child processes, all before waiting for
    # any. Then release the handles. Process.Dispose leaves the streams this script used open, so they are closed
    # first; that does not wait for a read still pending on a pipe that a leftover process holds.
    $started = @($runs | Where-Object { $_.PSObject.Properties['Process'] })
    foreach ($run in $started) { try { if (-not $run.Process.HasExited) { $run.Process.Kill($true) } } catch { } }
    foreach ($run in $started) {
        try { $null = $run.Process.WaitForExit(5000) } catch { }
        foreach ($stream in 'StandardInput', 'StandardOutput', 'StandardError') { try { $run.Process.$stream.Dispose() } catch { } }
        $run.Process.Dispose()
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
    # Notices worth seeing: agy's error lines, timeouts and permission messages. Without a result, stderr is the only
    # explanation, so its first lines show whatever they say. The full text is in stderr.txt.
    $stderrLines = @($Run.RawStderr -split "`r?`n" | Where-Object { $_.Trim() })
    $notices = @(if ($null -eq $result) { $stderrLines } else {
        $stderrLines | Where-Object { $_ -match '^(AGY_ERROR|error:|\[agy\]|jetski:|warning)' -or $_ -match 'quota|RESOURCE_EXHAUSTED|not signed in' }
    }) | Select-Object -First 4
    if ($notices) { $lines.Add('stderr: ' + ($notices -join ' | ')) }
    if ($Run.Held) {
        $lines.Add("note: agy's output stayed open after it exited (a process it started holds it); collected $([math]::Round($pipeGraceMs / 1000)) s later.")
    }
    if ($Run.Killed) {
        $lines.Add("hint: agy did not exit within $($TimeoutMinutes + 3) minutes and was killed" +
            $(if ($null -eq $result) { '; nothing usable came back.' } else { ', after it had printed the result below.' }))
    } elseif ($Run.ExitCode -eq 3 -and $Run.RawStderr -match 'RESOURCE_EXHAUSTED|quota') {
        $lines.Add('hint: this looks like an exhausted quota. Check with: agy usage')
    } elseif ($null -eq $result) {
        $why = if ($Run.ExitCode -ne 0) { ': it rejected its arguments or ended abnormally' } else { '' }
        $where = if ($notices) { 'See stderr above or in stderr.txt.' } else { 'Its stderr was empty too.' }
        $lines.Add("hint: agy printed no result$why. $where")
    } elseif ($Run.ExitCode -eq 0 -and -not $Run.Answer.Trim()) {
        $lines.Add('hint: agy finished without an answer, usually after an action it was not allowed to take. Rephrase the brief so it does not need that action, or choose another -Access.')
    }
    $lines.Add('----- answer -----')
    $lines.Add($Run.Answer.TrimEnd())
    $lines -join [Environment]::NewLine
}

# The code furthest from 0: a crash gives a negative code, which a plain maximum would hide behind a success.
$exitCode = 0
foreach ($run in $runs) {
    if ([math]::Abs([long]$run.ExitCode) -gt [math]::Abs([long]$exitCode)) { $exitCode = $run.ExitCode }
}
if ($Json) {
    foreach ($run in $runs) {
        # agy prints its result as one line of JSON. Without one (agy refused the arguments, or was killed), say what
        # came back, still as one line of JSON, so a parser never meets plain text.
        $raw = if ($null -ne $run.Result) { $run.ResultText.Trim() -replace '\r?\n', ' ' } else {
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
