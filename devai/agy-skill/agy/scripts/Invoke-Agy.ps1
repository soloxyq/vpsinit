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

    agy reports its work as it goes (--output-format stream-json): each step, each tool call and each piece of the
    answer, then its result. Each run's output folder holds prompt.md; events.jsonl (that stream) and stderr.txt, both
    written as they arrive, so a run still going can be followed and one that never finishes leaves them; and at the
    end result.json (agy's result, when it gave one) and response.md (the answer). When agy gives no final answer
    (it was killed, ended abnormally or finished without one), the answer is the text it streamed, and the report
    says so.
    A successful turn with a final answer deletes its saved conversation after writing these files. To follow up,
    use -KeepConversation on each turn except the last. -DeleteConversation takes one or more UUIDs on its own
    and exits 0 if all were deleted, 3 otherwise.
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

    [Parameter(ParameterSetName = 'Delete', Mandatory)]
    [string[]]$DeleteConversation,

    # agy's workspace: the folder it starts in and treats as the project.
    [Parameter(ParameterSetName = 'Text')]
    [Parameter(ParameterSetName = 'File')]
    [string]$WorkDir = (Get-Location).ProviderPath,

    [Parameter(ParameterSetName = 'Text')]
    [Parameter(ParameterSetName = 'File')]
    [ValidateSet('ReadOnly', 'Edit', 'Auto')]
    [string]$Access = 'ReadOnly',

    # Extra folders to add to agy's workspace, for example one holding a diff you prepared.
    [Parameter(ParameterSetName = 'Text')]
    [Parameter(ParameterSetName = 'File')]
    [string[]]$AddDir = @(),

    # Existing folders agy's file tools must not write or edit (Edit and Auto), where an empty entry is an error.
    # ReadOnly denies all writes already and ignores this.
    [Parameter(ParameterSetName = 'Text')]
    [Parameter(ParameterSetName = 'File')]
    [string[]]$ProtectDir = @(),

    [Parameter(ParameterSetName = 'Text')]
    [Parameter(ParameterSetName = 'File')]
    [string]$Model = 'gemini-4-neon-xhigh',

    # A JSON schema, inline (starting with "{") or a file path. The root must be "type": "object".
    [Parameter(ParameterSetName = 'Text')]
    [Parameter(ParameterSetName = 'File')]
    [string]$Schema,

    # Continue an earlier run: the conversation id from its report. Only with a single prompt.
    [Parameter(ParameterSetName = 'Text')]
    [Parameter(ParameterSetName = 'File')]
    [string]$Conversation,

    [Parameter(ParameterSetName = 'Text')]
    [Parameter(ParameterSetName = 'File')]
    [switch]$KeepConversation,

    # agy stops the turn and returns what it has after this long (exit 3). The hard kill comes 3 minutes later.
    [Parameter(ParameterSetName = 'Text')]
    [Parameter(ParameterSetName = 'File')]
    [ValidateRange(1, 240)]
    [int]$TimeoutMinutes = 20,

    # Output folder of a single run, or the parent of one subfolder per brief when there are several.
    [Parameter(ParameterSetName = 'Text')]
    [Parameter(ParameterSetName = 'File')]
    [string]$OutDir,

    # Print agy's JSON result instead of the report: one line, or one "<label><TAB><json>" line per brief. When
    # agy gave no result, or was not found, an object stands in for it: exit_code, stdout (what agy printed apart
    # from its events), stderr and, when agy streamed part of an answer, partial_response. Both forms include
    # conversation_deleted. The result.json file stays as agy wrote it.
    [Parameter(ParameterSetName = 'Text')]
    [Parameter(ParameterSetName = 'File')]
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
$utf8 = [Text.UTF8Encoding]::new($false)
# A shell that reads this script's output as UTF-8 (Git Bash, for one) would otherwise get the console code page.
if ([Console]::IsOutputRedirected -and [Console]::OutputEncoding.CodePage -ne 65001) {
    [Console]::OutputEncoding = $utf8
}
$jsonOptions = [Text.Json.JsonDocumentOptions]@{ MaxDepth = 1024 }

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

# One JSON object read with System.Text.Json, which keeps every value as written (ConvertFrom-Json turns text that
# looks like a date into a date); nothing for anything else. The caller disposes it.
function Open-JsonObject([string]$Text) {
    if (-not $Text.Trim()) { return }
    try { $doc = [Text.Json.JsonDocument]::Parse($Text, $jsonOptions) } catch { return }
    if ($doc.RootElement.ValueKind -eq [Text.Json.JsonValueKind]::Object) { return $doc }
    $doc.Dispose()
}

# A property of a JSON object read that way; nothing when the value is not an object or has no such property.
function Get-JsonProperty($Element, [string]$Name) {
    if ($null -eq $Element -or $Element.ValueKind -ne [Text.Json.JsonValueKind]::Object) { return }
    $value = [Text.Json.JsonElement]::new()
    if ($Element.TryGetProperty($Name, [ref]$value)) { $value }
}

# A string property's text; nothing when it is missing or not a string.
function Get-JsonString($Element, [string]$Name) {
    $value = Get-JsonProperty $Element $Name
    if ($null -ne $value -and $value.ValueKind -eq [Text.Json.JsonValueKind]::String) { $value.GetString() }
}

# One of agy's events: "event" names its kind, and the object of that name holds it. A log line of another process
# that merely has an "event" key is not one.
function Test-AgyEvent($Element) {
    $kind = Get-JsonString $Element 'event'
    $kind -cin 'init', 'step_update', 'result' -and (Get-JsonProperty $Element $kind).ValueKind -eq [Text.Json.JsonValueKind]::Object
}

# What agy printed with --output-format stream-json: one JSON event per line. "init" comes first, then a
# "step_update" for each step (a tool call, or a piece of the answer in "text_delta"), and last "result", whose object
# is what --output-format json prints alone: agy's status and conversation_id (both strings, present even when agy
# fails at the start), the response, usage and so on. A run that fails before it starts prints only the result, or
# nothing. A process agy started can write to the same output (see $pipeGraceMs), so a line that is none of agy's
# events is kept apart, and because text it wrote without a line end can stand in front of an event, each place on
# such a line where an object starts is tried. The result is the last result event whose object has agy's status and
# conversation_id: agy's own comes last.
function Read-AgyStream([string]$Text) {
    $resultText = $null
    $initId = $null
    $pieces = [ordered]@{}
    $failed = [ordered]@{}
    $other = [Collections.Generic.List[string]]::new()
    foreach ($line in $Text -split '\r?\n') {
        if (-not $line.Trim()) { continue }
        $at = 0
        $doc = Open-JsonObject $line
        if ($null -ne $doc -and -not (Test-AgyEvent $doc.RootElement)) { $doc.Dispose(); $doc = $null }
        if ($null -eq $doc) {
            foreach ($start in [regex]::Matches($line, '\{\s*"')) {
                if ($start.Index -eq 0) { continue }
                $doc = Open-JsonObject $line.Substring($start.Index)
                if ($null -ne $doc -and (Test-AgyEvent $doc.RootElement)) { $at = $start.Index; break }
                if ($null -ne $doc) { $doc.Dispose(); $doc = $null }
            }
        }
        if ($null -eq $doc) { $other.Add($line); continue }
        try {
            if ($at) { $other.Add($line.Substring(0, $at)) }
            $root = $doc.RootElement
            $kind = Get-JsonString $root 'event'
            if ($kind -ceq 'init' -and -not $initId) {
                # A killed run may have got no further than this.
                $initId = Get-JsonString $root 'conversation_id'
            } elseif ($kind -ceq 'result') {
                $result = Get-JsonProperty $root 'result'
                if ($null -ne (Get-JsonString $result 'status') -and $null -ne (Get-JsonString $result 'conversation_id')) {
                    $resultText = $result.GetRawText()
                }
            } elseif ($kind -ceq 'step_update') {
                $step = Get-JsonProperty $root 'step_update'
                $type = Get-JsonString $step 'step_type'
                if ($type -ceq 'agent_response') {
                    $delta = Get-JsonString $step 'text_delta'
                    if ($null -ne $delta) {
                        $index = Get-JsonProperty $step 'step_index'
                        $key = if ($null -ne $index) { $index.GetRawText() } else { '' }
                        if (-not $pieces.Contains($key)) { $pieces[$key] = [Text.StringBuilder]::new() }
                        $null = $pieces[$key].Append($delta)
                    }
                } elseif ($type -ceq 'tool' -and (Get-JsonString $step 'state') -ceq 'ERROR') {
                    # A failed tool call. One a deny rule refused says so in its error message ("Permission denied for
                    # write_file(...). Matches user-configured deny rule."); others are often harmless, such as reading a
                    # file that does not exist.
                    $info = Get-JsonProperty $step 'tool_info'
                    $name = Get-JsonString $step 'tool_name'
                    if (-not $name) { $name = Get-JsonString $info 'name' }
                    if (-not $name) { $name = 'tool' }
                    $message = Get-JsonString (Get-JsonProperty $info 'error') 'message'
                    $label = if ($message -match 'deny rule') { "$name (denied)" } else { $name }
                    $failed[$label] = 1 + [int]$failed[$label]
                }
            }
        } finally { $doc.Dispose() }
    }
    [pscustomobject]@{
        ResultText = $resultText
        InitId = $initId
        # Each step's pieces joined, the steps apart by a blank line.
        Streamed = @($pieces.Values | ForEach-Object { $_.ToString().Trim() } | Where-Object { $_ }) -join "`n`n"
        ToolErrors = @($failed.Keys | ForEach-Object { if ($failed[$_] -gt 1) { "$_ x$($failed[$_])" } else { $_ } })
        Other = ($other -join "`n").Trim()
    }
}

function Find-Agy {
    if ($env:AGY_EXE -and (Test-Path -LiteralPath $env:AGY_EXE -PathType Leaf)) { return $env:AGY_EXE }
    $command = Get-Command agy -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) { return $command.Source }
    $default = Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe'
    if (Test-Path -LiteralPath $default -PathType Leaf) { return $default }
}

# Check ids from agy too. A flag in place of an id could make clean select other conversations.
$uuid = '\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\z'

function Remove-Transcript([string]$Data, [string]$Id) {
    # clean leaves the transcript. Never scan for other folders without a database: a new run can have one too.
    $brain = Join-Path $Data 'brain'
    $path = Join-Path $brain $Id
    if (-not (Test-Path -LiteralPath $path -PathType Container)) { return }
    $parent = Get-Item -LiteralPath $brain -Force
    $folder = Get-Item -LiteralPath $path -Force
    if ($folder.Parent.FullName -ne $parent.FullName -or
        ($parent.Attributes -bor $folder.Attributes) -band [IO.FileAttributes]::ReparsePoint) {
        return "left brain\$Id in place because it is not a direct folder under brain or involves a link."
    }
    Remove-Item -LiteralPath $folder.FullName -Recurse -Force
}

# One id per call so failures can be reported separately, including in delete-only mode.
function Remove-Conversation([string]$Id) {
    $outcome = @{ Deleted = $false; Note = $null }
    $PSNativeCommandUseErrorActionPreference = $false
    try {
        if ($Id -notmatch $uuid) { throw 'agy did not give a conversation UUID.' }
        if (-not $agy) { throw 'agy was not found.' }
        $message = & $agy conversations clean --yes $Id 2>&1
        if ($LASTEXITCODE -ne 0) { throw "agy conversations clean exited $LASTEXITCODE. $($message -join ' ')" }
        # Check the database even when there is no transcript folder.
        $data = if ($env:AGY_DATA_DIR) { $env:AGY_DATA_DIR } else { Join-Path $HOME '.gemini\antigravity-cli' }
        if (Test-Path -LiteralPath (Join-Path $data "conversations\$Id.db")) {
            throw "agy conversations clean exited 0 but conversations\$Id.db still exists."
        }
        $outcome.Deleted = $true
        $outcome.Note = Remove-Transcript $data $Id
    } catch {
        $why = ($_.Exception.Message -replace '\s+', ' ').Trim()
        $outcome.Note = if ($outcome.Deleted) { "could not remove brain\$Id. $why" } else { $why }
    }
    $outcome
}

if ($PSCmdlet.ParameterSetName -eq 'Delete') {
    # A PowerShell array or one comma-separated argument from pwsh -File. Check the whole list before the first call.
    $ids = $DeleteConversation -split '\s*,\s*'
    foreach ($id in $ids) {
        if ($id -notmatch $uuid) { throw '-DeleteConversation requires a UUID for each conversation.' }
    }
    $agy = Find-Agy
    $code = 0
    foreach ($id in $ids) {
        $outcome = Remove-Conversation $id
        if ($outcome.Deleted) {
            "$($id): deleted" + $(if ($outcome.Note) { " (note: $($outcome.Note))" })
        } else {
            "$($id): failed. $($outcome.Note)"
            $code = 3
        }
    }
    exit $code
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
        $raw = [ordered]@{ exit_code = 127; stdout = ''; stderr = $message; conversation_deleted = $false } | ConvertTo-Json -Compress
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
$argv.AddRange([string[]]@('--model', $Model, '--output-format', 'stream-json', '--disable-slash-commands',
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
    # A folder used before can hold an earlier run's answer and result. This run may leave neither (it gives no result,
    # or is stopped), and the earlier ones must not pass for its own.
    foreach ($name in 'result.json', 'response.md') {
        $stale = Join-Path $run.OutDir $name
        if (Test-Path -LiteralPath $stale -PathType Leaf) { Remove-Item -LiteralPath $stale -Force }
    }
}

# --- Start every run, then collect them --------------------------------------------------------------------
# agy's stdout and stderr are read in pieces as they arrive. They normally end the moment agy exits, but a process
# agy started can inherit a pipe and keep it open long after; waiting for that end would hold the run up as long.
# Everything agy printed has arrived by the time it exits, so a short wait after the exit is enough.
$pipeGraceMs = 5000
# Files written while agy runs, closed at the end whatever happens.
$liveFiles = [Collections.Generic.List[IDisposable]]::new()
# A file other processes can read while this script writes to it (Get-Content can; [IO.File]::ReadAllText, which
# asks that nobody write, cannot). Each piece goes to disk as it is written.
function New-LiveFile([string]$Path) {
    $writer = [IO.StreamWriter]::new([IO.FileStream]::new($Path, [IO.FileMode]::Create, [IO.FileAccess]::Write, [IO.FileShare]::Read), $utf8)
    $writer.AutoFlush = $true
    $liveFiles.Add($writer)
    $writer
}
function New-PipeReader([IO.StreamReader]$Reader, [IO.StreamWriter]$File) {
    $pipe = [pscustomobject]@{ Reader = $Reader; Buffer = [char[]]::new(65536); Text = [Text.StringBuilder]::new(); Pending = $null; Ended = $false; File = $File }
    $pipe.Pending = $Reader.ReadAsync($pipe.Buffer, 0, $pipe.Buffer.Length)
    $pipe
}
# Takes in what has arrived, without waiting, and at most 16 pieces at a time: output that keeps coming must not hold
# up the other runs, the hard limit or Ctrl+C. A failed read ends the stream like its end does. Each piece is also
# saved at once, so a long run can be followed and a run that never finishes leaves what it printed.
function Receive-Pipe($Pipe) {
    for ($pieces = 0; $pieces -lt 16 -and -not $Pipe.Ended -and $Pipe.Pending.IsCompleted; $pieces++) {
        $count = 0
        try { $count = $Pipe.Pending.GetAwaiter().GetResult() } catch { }
        if ($count -le 0) { $Pipe.Ended = $true; break }
        $null = $Pipe.Text.Append($Pipe.Buffer, 0, $count)
        if ($null -ne $Pipe.File) { $Pipe.File.Write($Pipe.Buffer, 0, $count) }
        $Pipe.Pending = $Pipe.Reader.ReadAsync($Pipe.Buffer, 0, $Pipe.Buffer.Length)
    }
}
function Close-PipeFile($Pipe) {
    if ($null -ne $Pipe.File) { $file = $Pipe.File; $Pipe.File = $null; $file.Dispose() }
}

# Collects a run that has ended: what it printed is in its folder, and the answer picked out.
function Complete-Run($Run) {
    Receive-Pipe $Run.Out
    Receive-Pipe $Run.Err
    Close-PipeFile $Run.Out
    Close-PipeFile $Run.Err
    $stdout = $Run.Out.Text.ToString()
    $stderr = $Run.Err.Text.ToString()
    $stream = Read-AgyStream $stdout
    $resultText = $stream.ResultText
    $result = ConvertFrom-JsonObject $resultText
    if ($null -eq $result) { $resultText = $null }
    $answer = ''
    if ($null -ne $resultText) {
        # Taken from agy's own text: turned into PowerShell objects and back, a time with an offset would become local
        # time, a long decimal would be rounded, and an answer that is only a date would no longer read as agy wrote it.
        $doc = [Text.Json.JsonDocument]::Parse($resultText, $jsonOptions)
        try {
            $structured = Get-JsonProperty $doc.RootElement 'structured_output'
            $response = Get-JsonProperty $doc.RootElement 'response'
            if ($null -ne $structured -and $structured.ValueKind -ne [Text.Json.JsonValueKind]::Null) { $answer = $structured.GetRawText() }
            elseif ($null -ne $response -and $response.ValueKind -eq [Text.Json.JsonValueKind]::String) { $answer = $response.GetString() }
            elseif ($null -ne $response -and $response.ValueKind -ne [Text.Json.JsonValueKind]::Null) { $answer = $response.GetRawText() }
        } finally { $doc.Dispose() }
    }
    # No final answer (agy was killed, ended abnormally or finished without one): what it streamed is the next best.
    $partial = -not $answer.Trim() -and [bool]$stream.Streamed
    if ($partial) { $answer = $stream.Streamed }
    if ($null -ne $resultText) { [IO.File]::WriteAllText((Join-Path $Run.OutDir 'result.json'), $resultText, $utf8) }
    [IO.File]::WriteAllText((Join-Path $Run.OutDir 'response.md'), $answer, $utf8)
    # Killed only when the kill ended it (exit code -1): agy can exit on its own a moment before, with its result.
    $Run.Killed = $Run.Killed -and $Run.Process.ExitCode -eq -1
    $Run | Add-Member -NotePropertyMembers @{
        ExitCode = if ($Run.Killed) { 124 } else { $Run.Process.ExitCode }
        Seconds = [math]::Round($Run.Clock.Elapsed.TotalSeconds)
        Held = -not ($Run.Out.Ended -and $Run.Err.Ended)
        ResultText = $resultText
        Result = $result
        InitId = $stream.InitId
        OtherStdout = $stream.Other
        RawStderr = $stderr
        Answer = $answer
        Partial = $partial
        ToolErrors = $stream.ToolErrors
    }
}

$clock = [Diagnostics.Stopwatch]::StartNew()
try {
    foreach ($run in $runs) {
        # The files first: one that cannot be created stops the script before this run's agy starts.
        $eventsFile = New-LiveFile (Join-Path $run.OutDir 'events.jsonl')
        $stderrFile = New-LiveFile (Join-Path $run.OutDir 'stderr.txt')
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
            Out = New-PipeReader $run.Process.StandardOutput $eventsFile
            Err = New-PipeReader $run.Process.StandardError $stderrFile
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
    # What a stopped run had printed stays in its files, up to the last piece taken in before the stop: each piece
    # went to disk as it came.
    foreach ($file in $liveFiles) { try { $file.Dispose() } catch { } }
}

# Finish cleanup after the files are saved and the processes released. A clean must not hold up another run's
# output or its hard limit. Only the result can authorize deletion. The init id also lets us report a cut-off run.
foreach ($run in $runs) {
    $id = Get-Field $run.Result 'conversation_id'
    $success = $run.ExitCode -eq 0 -and (Get-Field $run.Result 'status') -ceq 'SUCCESS' -and
        -not $run.Partial -and $run.Answer.Trim()
    $missing = $false
    if ($Conversation -and $run.ExitCode -ne 0) {
        # agy echoes the requested id in its ERROR result even when that conversation does not exist.
        $message = 'conversation "' + $Conversation + '" not found'
        $missing = (Get-Field $run.Result 'error') -eq $message -or
            ($run.RawStderr -split '\r?\n') -contains "error: $message"
    }
    $cleanup = @{ Deleted = $false }
    if ($success -and -not $KeepConversation) {
        if (($run.InitId -and $run.InitId -ne $id) -or ($Conversation -and $Conversation -ne $id)) {
            $cleanup.Note = 'The conversation ids do not agree.'
        } else {
            $cleanup = Remove-Conversation $id
        }
        if (-not $cleanup.Deleted) { $cleanup.Note = "conversation is still saved. $($cleanup.Note)" }
    }
    $run | Add-Member -NotePropertyMembers @{
        ConversationId = if ($id) { $id } elseif ($run.InitId) { $run.InitId } else { $Conversation }
        Missing = $missing
        Cleanup = $cleanup
        ShowDelete = -not $success -or $cleanup.Note
    }
}

# --- Reports -----------------------------------------------------------------------------------------------
function Format-Report($Run) {
    $result = $Run.Result
    $status = Get-Field $result 'status'
    $lines = [Collections.Generic.List[string]]::new()
    $lines.Add("agy run: status=$(if ($status) { $status } else { 'none' }) exit=$($Run.ExitCode) time=$($Run.Seconds)s access=$Access model=$Model")
    $conversationId = $Run.ConversationId
    if ($Run.Missing) {
        $lines.Add('hint: the conversation may have been deleted after its run. Successful runs delete theirs unless you use -KeepConversation. Start a new run with a full brief.')
    } elseif ($Run.Cleanup.Deleted) {
        $lines.Add('conversation: deleted')
    } elseif ($conversationId -match $uuid) {
        $lines.Add("conversation: $conversationId  (follow up with -Conversation $conversationId)")
        if ($Run.ShowDelete) { $lines.Add("delete: -DeleteConversation $conversationId") }
    }
    if ($Run.Cleanup.Note) { $lines.Add("note: $($Run.Cleanup.Note)") }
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
    # Tool calls that failed, from agy's events; "(denied)" marks those a deny rule refused.
    if ($Run.ToolErrors) { $lines.Add("tool errors: $($Run.ToolErrors -join ', ')") }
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
    if ($Run.Partial) { $lines.Add('note: agy gave no final answer; the answer below is the text it streamed before it stopped.') }
    if ($Run.Killed) {
        $lines.Add("hint: agy did not exit within $($TimeoutMinutes + 3) minutes and was killed" + $(
            if ($null -ne $result) { ', after it had printed the result below.' }
            elseif ($Run.Partial) { '; the answer below is only what it had streamed.' }
            else { '; nothing usable came back.' }))
    } elseif ($Run.ExitCode -eq 3 -and $Run.RawStderr -match 'RESOURCE_EXHAUSTED|quota') {
        $lines.Add('hint: this looks like an exhausted quota. Check with: agy usage')
    } elseif ($null -eq $result) {
        $why = if ($Run.ExitCode -ne 0) { ': it rejected its arguments or ended abnormally' } else { '' }
        $where = if ($notices) { 'See stderr above or in stderr.txt.' } else { 'Its stderr was empty too.' }
        $lines.Add("hint: agy printed no result$why. $where")
    } elseif ($Run.ExitCode -eq 0 -and ($Run.Partial -or -not $Run.Answer.Trim())) {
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
        # agy's result as agy wrote it, on one line. Without one (agy refused its arguments, ended abnormally or was
        # killed), say what came back, still as one line of JSON, so a parser never meets plain text. agy's events stay
        # out of it: a long run streams many, and they are all in events.jsonl.
        $raw = if ($null -ne $run.ResultText) {
            # Append to the nonempty result object without rounding decimals or converting dates.
            $line = $run.ResultText.Trim() -replace '\r?\n', ' '
            $line.Substring(0, $line.Length - 1) + ',"conversation_deleted":' + $run.Cleanup.Deleted.ToString().ToLowerInvariant() + '}'
        } else {
            $standIn = [ordered]@{ exit_code = $run.ExitCode; stdout = $run.OtherStdout; stderr = $run.RawStderr.Trim(); conversation_deleted = $false }
            if ($run.Partial) { $standIn.partial_response = $run.Answer }
            $standIn | ConvertTo-Json -Compress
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
