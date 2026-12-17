#requires -Version 7.2
# Regression checks for Invoke-Agy.ps1 against a fake agy (built from fake-agy.cs, which prints agy's stream-json events
# and reports the exact arguments it got), so no Gemini quota is used:
#   pwsh -NoProfile -File .\run-fake-tests.ps1 [-Script <path to Invoke-Agy.ps1>] [-Slow]
# Without -Script it tests the copy in ..\agy. -Slow adds the hard-limit check, which takes about 4 minutes.
# Everything it builds and writes goes to a new folder under %TEMP%, removed at the end. Needs csc.exe from
# .NET Framework 4, which Windows 10 and 11 include.
# Exit code: the number of failed checks.
param(
    [string]$Script = (Join-Path $PSScriptRoot '..\agy\scripts\Invoke-Agy.ps1'),
    [switch]$Slow
)
$ErrorActionPreference = 'Stop'
$Script = (Resolve-Path -LiteralPath $Script).ProviderPath
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc -PathType Leaf)) { throw "csc.exe from .NET Framework 4 was not found at $csc" }
$id = [guid]::NewGuid().ToString('N').Substring(0, 8)
$t = Join-Path ([IO.Path]::GetTempPath()) "agy-wrapper-tests-$id"
$null = New-Item -ItemType Directory $t
# A name of its own for this run's fake and the child processes it starts, so checks count and stop only those.
$fakeName = "fake-agy-$id"
$savedEnv = @{ AGY_EXE = $env:AGY_EXE; FAKE_AGY_READ_DELAY_MS = $env:FAKE_AGY_READ_DELAY_MS; FAKE_AGY_START_DIR = $env:FAKE_AGY_START_DIR
    FAKE_AGY_AWAIT_STARTED = $env:FAKE_AGY_AWAIT_STARTED; AGY_DATA_DIR = $env:AGY_DATA_DIR
    FAKE_AGY_CLEAN_LOG = $env:FAKE_AGY_CLEAN_LOG; FAKE_AGY_FAIL_CLEAN = $env:FAKE_AGY_FAIL_CLEAN }
$fails = 1
try {
    $env:AGY_EXE = Join-Path $t "$fakeName.exe"
    $env:AGY_DATA_DIR = Join-Path $t 'agy data'
    $env:FAKE_AGY_CLEAN_LOG = Join-Path $t 'clean.log'
    $env:FAKE_AGY_FAIL_CLEAN = $null
    $brain = Join-Path $env:AGY_DATA_DIR 'brain'
    $db = Join-Path $env:AGY_DATA_DIR 'conversations'
    $null = New-Item -ItemType Directory -Force $brain, $db
    # Set only by the checks that need them.
    $env:FAKE_AGY_READ_DELAY_MS = $env:FAKE_AGY_START_DIR = $env:FAKE_AGY_AWAIT_STARTED = $null
    $null = & $csc /nologo "/out:$env:AGY_EXE" (Join-Path $PSScriptRoot 'fake-agy.cs')
    if ($LASTEXITCODE) { throw 'Could not compile fake-agy.cs' }
    $work = Join-Path $t 'work'; $briefs = Join-Path $t 'briefs'; $out = Join-Path $t 'out'
    foreach ($d in $work, $briefs, $out, "$briefs\sub") { $null = New-Item -ItemType Directory $d }
    foreach ($f in 'review.md', 'review-2.md', 'sub\Review.md', 'review..md', '...md', 'my review (v2).md') { Set-Content -LiteralPath "$briefs\$f" "brief $f 中文" -Encoding utf8 }
    Set-Content -LiteralPath "$briefs\crash.md" 'CRASH brief' -Encoding utf8
    $results = [Collections.Generic.List[string]]::new()
    function Test-Case([string]$Name, [bool]$Ok, [string]$Detail) {
        $results.Add(('{0} {1}{2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $(if ($Detail) { " -- $Detail" } else { '' })))
    }
    $script:outNo = 0
    function New-OutDir { $script:outNo++; Join-Path $out ('r{0:d3}' -f $script:outNo) }
    # Runs the wrapper with -Json on one inline prompt; returns the fake's result (argv, cwd, ...), or $null.
    function Invoke-Fake([hashtable]$Params = @{}, [string]$Prompt = 'q') {
        $p = @{ WorkDir = $work; OutDir = (New-OutDir); Json = $true }
        foreach ($key in $Params.Keys) { $p[$key] = $Params[$key] }
        $lines = @(& $Script $Prompt @p)
        if ($lines.Count -ne 1) { return $null }
        try { $lines[0] | ConvertFrom-Json } catch { $null }
    }
    function Get-ArgValue($Argv, [string]$Name) {
        if (-not $Argv) { return }
        $i = [array]::IndexOf([string[]]$Argv, $Name)
        if ($i -ge 0 -and $i + 1 -lt $Argv.Count) { $Argv[$i + 1] }
    }
    function Get-ArgCount($Argv, [string]$Name) { @($Argv | Where-Object { $_ -ceq $Name }).Count }
    # A saved file's text, or $null when the wrapper did not write it (a check then fails instead of stopping the run).
    function Get-Text([string]$Path) { if (Test-Path -LiteralPath $Path -PathType Leaf) { [IO.File]::ReadAllText($Path) } }
    # Take just the clean calls since the last check.
    function Read-CleanLog {
        $calls = Get-Text $env:FAKE_AGY_CLEAN_LOG
        [IO.File]::WriteAllText($env:FAKE_AGY_CLEAN_LOG, '')
        if ($calls) { $calls.TrimEnd() -split '\r?\n' }
    }
    # What --settings carried (agentMode, permissions), as a hashtable; nothing without --settings.
    function Get-Settings($Argv) { $s = Get-ArgValue $Argv '--settings'; if ($s) { $s | ConvertFrom-Json -AsHashtable } }
    # Waits up to five seconds for this run's fakes to end (a killed process tree takes a moment); returns how many are left.
    function Wait-NoFake {
        $wait = [Diagnostics.Stopwatch]::StartNew()
        while (@(Get-Process -Name $fakeName -ErrorAction SilentlyContinue).Count -and $wait.ElapsedMilliseconds -lt 5000) { Start-Sleep -Milliseconds 50 }
        @(Get-Process -Name $fakeName -ErrorAction SilentlyContinue).Count
    }
    # Ends this run's fakes that a check left behind, and waits until they are gone, so the next check starts clean.
    function Stop-Fakes {
        $wait = [Diagnostics.Stopwatch]::StartNew()
        while (($left = @(Get-Process -Name $fakeName -ErrorAction SilentlyContinue)).Count -and $wait.ElapsedMilliseconds -lt 5000) {
            $left | Stop-Process -Force -ErrorAction SilentlyContinue
            Start-Sleep -Milliseconds 100
        }
    }

    # --- Briefs and output folders ---
    # Names that collide get distinct folders: sub\Review.md collides with review (folder names ignore case), then with
    # review-2.
    $o = New-OutDir
    $null = & $Script -WorkDir $work -OutDir $o -PromptFile "$briefs\review.md", "$briefs\review-2.md", "$briefs\sub\Review.md"
    $folders = @(Get-ChildItem $o -Directory | ForEach-Object Name | Sort-Object)
    $prompts = @($folders | ForEach-Object { "$(Get-Text "$o\$_\prompt.md")".Trim() })
    Test-Case 'labels unique' (($folders -join ',') -eq 'review,review-2,review-3' -and @($prompts | Select-Object -Unique).Count -eq 3) "folders=$($folders -join ','); prompts=$($prompts -join ' / ')"

    # Names Windows would fold together or read as a path: "review." is review's folder, ".." the one above.
    $o = Join-Path (New-OutDir) 'inner'
    $null = & $Script -WorkDir $work -OutDir $o -PromptFile "$briefs\review.md", "$briefs\review..md", "$briefs\...md"
    $folders = @(Get-ChildItem $o -Directory | ForEach-Object Name | Sort-Object)
    $prompts = @($folders | ForEach-Object { "$(Get-Text "$o\$_\prompt.md")".Trim() })
    $beside = @(Get-ChildItem (Split-Path $o) -File).Count
    Test-Case 'labels stay inside OutDir' (($folders -join ',') -eq 'brief,review,review-2' -and @($prompts | Select-Object -Unique).Count -eq 3 -and $beside -eq 0) "folders=$($folders -join ','); files beside OutDir=$beside"

    # Other characters become "_", so a label reads the same as a folder name, a block header and a -Json line's start.
    $o = New-OutDir
    $report = (& $Script -WorkDir $work -OutDir $o -PromptFile "$briefs\my review (v2).md", "$briefs\review.md") -join "`n"
    $folders = @(Get-ChildItem $o -Directory | ForEach-Object Name | Sort-Object)
    Test-Case 'labels: other characters replaced' (($folders -join ',') -eq 'my_review__v2_,review' -and $report -match '(?m)^===== my_review__v2_ =====\r?$') "folders=$($folders -join ',')"

    # --- -Json ---
    $j = @(& $Script 'q' -WorkDir $work -OutDir (New-OutDir) -Json); $code = $LASTEXITCODE
    $parsed = $null; try { $parsed = $j[0] | ConvertFrom-Json } catch { }
    Test-Case 'json single success' ($j.Count -eq 1 -and $parsed.status -eq 'SUCCESS' -and $code -eq 0 -and
        $parsed.conversation_deleted -is [bool] -and $parsed.conversation_deleted) "lines=$($j.Count) exit=$code"

    # agy refused its arguments and printed no JSON: one line of JSON stands in, with the exit code and stderr.
    $j = @(& $Script 'q' -WorkDir $work -OutDir (New-OutDir) -Json -Model usage-error); $code = $LASTEXITCODE
    $parsed = $null; try { $parsed = $j[0] | ConvertFrom-Json } catch { }
    Test-Case 'json without a result' ($j.Count -eq 1 -and $parsed.exit_code -eq 2 -and $parsed.stderr -match 'flags provided' -and $code -eq 2 -and
        $parsed.conversation_deleted -is [bool] -and -not $parsed.conversation_deleted) "lines=$($j.Count) exit=$code json=$($j[0])"
    # agy's own ERROR result (an unknown model) comes through as it is.
    $j = @(& $Script 'q' -WorkDir $work -OutDir (New-OutDir) -Json -Model unknown); $code = $LASTEXITCODE
    $parsed = $null; try { $parsed = $j[0] | ConvertFrom-Json } catch { }
    Test-Case 'json error result' ($j.Count -eq 1 -and $parsed.status -eq 'ERROR' -and $parsed.error -match 'invalid model' -and $code -eq 1) "lines=$($j.Count) exit=$code json=$($j[0])"

    # Several briefs: "label<TAB>json" per brief, in the order given.
    $null = Read-CleanLog
    $j = @(& $Script -WorkDir $work -OutDir (New-OutDir) -Json -PromptFile "$briefs\review.md", "$briefs\review-2.md")
    $pairs = @($j | ForEach-Object { $parts = $_ -split "`t", 2; '{0}={1}' -f $parts[0], $(if ($parts.Count -eq 2) { try { ($parts[1] | ConvertFrom-Json).status } catch { 'bad json' } }) })
    Test-Case 'json batch' (($pairs -join ',') -eq 'review=SUCCESS,review-2=SUCCESS') ($pairs -join ',')
    $batch = @($j | ForEach-Object { try { ($_ -split "`t", 2)[1] | ConvertFrom-Json } catch { } })
    $calls = @(Read-CleanLog)
    Test-Case 'batch cleans each conversation once' ($batch.Count -eq 2 -and $batch[0].conversation_id -ne $batch[1].conversation_id -and
        $batch[0].conversation_deleted -and $batch[1].conversation_deleted -and $calls.Count -eq 2 -and
        $calls -contains "conversations clean --yes $($batch[0].conversation_id)" -and $calls -contains "conversations clean --yes $($batch[1].conversation_id)") "$calls"

    # A crash in a batch: its negative exit code is the batch's, not hidden behind the other run's 0. The crash comes
    # first here and last in the report check below, so neither the first nor the last run's code passes for it.
    $j = @(& $Script -WorkDir $work -OutDir (New-OutDir) -Json -PromptFile "$briefs\crash.md", "$briefs\review.md"); $code = $LASTEXITCODE
    $crash = $null; try { $crash = (@($j | Where-Object { $_ -like "crash`t*" })[0] -split "`t", 2)[1] | ConvertFrom-Json } catch { }
    $other = $null; try { $other = (@($j | Where-Object { $_ -like "review`t*" })[0] -split "`t", 2)[1] | ConvertFrom-Json } catch { }
    Test-Case 'json batch with a crash' ($code -eq -1073741819 -and $j.Count -eq 2 -and $crash.exit_code -eq -1073741819 -and $other.status -eq 'SUCCESS') "exit=$code lines=$($j.Count)"
    $calls = @(Read-CleanLog)
    Test-Case 'a crash does not prevent cleanup of the other brief' (-not $crash.conversation_deleted -and $other.conversation_deleted -and
        $calls.Count -eq 1 -and $calls[0] -eq "conversations clean --yes $($other.conversation_id)") "$calls"

    # --- Arguments passed to agy ---
    $r = Invoke-Fake
    $a = $r.argv
    $s = Get-Settings $a
    # The default access is ReadOnly: no mode flag, the Default agent mode and every write and command denied.
    $readOnly = $s -and $s.agentMode -ceq '' -and (@($s.permissions.deny) -join '|') -eq 'write_file(*)|edit_file(*)|command(*)' -and
        (Get-ArgCount $a '--mode') -eq 0 -and (Get-ArgCount $a '--sandbox') -eq 0
    $ok = (Get-ArgValue $a '--model') -ceq 'gemini-4-neon-xhigh' -and (Get-ArgValue $a '--output-format') -ceq 'stream-json' -and
        (Get-ArgCount $a '--disable-slash-commands') -eq 1 -and (Get-ArgValue $a '--print-timeout') -ceq '20m' -and $r.cwd -eq $work -and
        (Get-ArgCount $a '--add-dir') -eq 0 -and (Get-ArgCount $a '--json-schema') -eq 0 -and (Get-ArgCount $a '--conversation') -eq 0 -and $readOnly
    Test-Case 'default arguments' $ok "argv=$($a -join ' '); cwd=$($r.cwd)"

    $add1 = Join-Path $t 'add-1'; $add2 = Join-Path $t 'add-2'; $null = New-Item -ItemType Directory $add1, $add2
    $r = Invoke-Fake @{ Model = 'm2'; TimeoutMinutes = 7; AddDir = @($add1, $add2) }
    $a = $r.argv
    $adds = @(for ($i = 0; $i -lt $a.Count - 1; $i++) { if ($a[$i] -ceq '--add-dir') { $a[$i + 1] } })
    Test-Case 'given arguments' ((Get-ArgValue $a '--model') -ceq 'm2' -and (Get-ArgValue $a '--print-timeout') -ceq '7m' -and ($adds -join '|') -eq "$add1|$add2") "argv=$($a -join ' ')"

    $schemaText = '{"type":"object","properties":{"when":{"type":"string"}}}'
    $schemaFile = Join-Path $t 'schema.json'; Set-Content -LiteralPath $schemaFile $schemaText -Encoding utf8
    $r = Invoke-Fake @{ Schema = $schemaText }
    $r2 = Invoke-Fake @{ Schema = $schemaFile }
    Test-Case 'schema passed' ((Get-ArgValue $r.argv '--json-schema') -ceq $schemaText -and (Get-ArgValue $r2.argv '--json-schema') -eq $schemaFile) ''

    # -Conversation: empty or blank throws, an id reaches agy, and it takes a single prompt.
    foreach ($blank in '', '   ') {
        $threw = $false; try { $null = & $Script 'q' -WorkDir $work -OutDir (New-OutDir) -Conversation $blank } catch { $threw = $_.Exception.Message -match 'Conversation is empty' }
        Test-Case "conversation '$blank' throws" $threw ''
    }
    $r = Invoke-Fake @{ Conversation = 'abc-123' }
    Test-Case 'conversation id passed' ((Get-ArgValue $r.argv '--conversation') -ceq 'abc-123') ''
    $threw = $false; try { $null = & $Script -WorkDir $work -OutDir (New-OutDir) -Conversation 'abc-123' -PromptFile "$briefs\review.md", "$briefs\review-2.md" } catch { $threw = $_.Exception.Message -match 'single prompt' }
    Test-Case 'conversation with several briefs throws' $threw ''

    # --- Conversation cleanup ---
    # Keep a conversation for two more turns. The last one cleans only its own transcript, leaving another
    # conversation's folder alone even though neither has a database.
    $null = Read-CleanLog
    $o = New-OutDir
    $report = & $Script 'q' -WorkDir $work -OutDir $o -KeepConversation
    $conv = (Get-Text "$o\result.json" | ConvertFrom-Json).conversation_id
    $r = Invoke-Fake @{ Conversation = $conv; KeepConversation = $true }
    Test-Case 'keep a conversation and its follow-up' ($report.Contains("conversation: $conv  (follow up with -Conversation $conv)") -and
        $r.conversation_id -eq $conv -and $r.conversation_deleted -is [bool] -and -not $r.conversation_deleted -and -not (Read-CleanLog)) "conversation=$conv"
    $other = [guid]::NewGuid().ToString()
    $null = New-Item -ItemType Directory "$brain\$conv", "$brain\$other"
    Set-Content -LiteralPath "$brain\$conv\transcript.txt" 'answer'
    $r = Invoke-Fake @{ Conversation = $conv }
    $calls = @(Read-CleanLog)
    Test-Case 'last follow-up cleans just its own transcript' ($r.conversation_deleted -and $calls.Count -eq 1 -and
        $calls[0] -ceq "conversations clean --yes $conv" -and -not (Test-Path -LiteralPath "$brain\$conv") -and
        (Test-Path -LiteralPath "$brain\$other")) "$calls"

    # A failed resume can still name the requested conversation in the result.
    $report = & $Script 'MISSING' -Conversation $conv -WorkDir $work -OutDir (New-OutDir); $code = $LASTEXITCODE
    Test-Case 'missing conversation needs a new brief' ($code -eq 1 -and $report -match '^agy run: status=ERROR exit=1 ' -and
        $report.Contains("error: conversation `"$conv`" not found") -and $report -match '(?m)^hint: .*deleted' -and
        $report -match '-KeepConversation' -and $report -match 'full brief' -and $report -notmatch '(?m)^(conversation|delete):|follow up with|-DeleteConversation' -and
        -not (Read-CleanLog)) "exit=$code"

    # Each case trips just one guard. The fake logs even calls that clean itself would reject.
    $guards = [ordered]@{
        'invalid UUID' = @{ Prompt = 'BADID'; Params = @{}; Reason = 'conversation UUID' }
        'init id differs' = @{ Prompt = 'WRONGRESULT'; Params = @{}; Reason = 'ids do not agree' }
        'requested id differs' = @{ Prompt = 'WRONGFOLLOWUP'; Params = @{ Conversation = $conv }; Reason = 'ids do not agree' }
    }
    foreach ($name in $guards.Keys) {
        $case = $guards[$name]; $params = $case.Params
        $report = & $Script $case.Prompt -WorkDir $work -OutDir (New-OutDir) @params; $code = $LASTEXITCODE
        $calls = @(Read-CleanLog)
        Test-Case "automatic clean skipped: $name" ($code -eq 0 -and $report -match '^agy run: status=SUCCESS exit=0 ' -and
            -not $calls -and $report -match "(?m)^note: .*still saved.*$($case.Reason)") "exit=$code calls=$calls"
    }

    $linkId = [guid]::NewGuid().ToString()
    $target = New-Item -ItemType Directory (Join-Path $t 'junction target')
    $marker = Join-Path $target.FullName 'keep.txt'
    Set-Content -LiteralPath $marker 'keep' -NoNewline
    $link = New-Item -ItemType Junction -Path "$brain\$linkId" -Target $target.FullName
    $report = & $Script 'q' -Conversation $linkId -WorkDir $work -OutDir (New-OutDir); $code = $LASTEXITCODE
    $calls = @(Read-CleanLog)
    $kept = Get-Item -LiteralPath $link.FullName -ErrorAction SilentlyContinue
    Test-Case 'clean leaves a transcript junction and its target alone' ($code -eq 0 -and $calls.Count -eq 1 -and
        $calls[0] -eq "conversations clean --yes $linkId" -and $report -match '(?m)^note: .*link' -and
        $kept.LinkType -eq 'Junction' -and (Get-Text $marker) -ceq 'keep') "exit=$code link=$($kept.LinkType)"

    # A clean error or a remaining database keeps both the conversation and its transcript.
    $env:FAKE_AGY_FAIL_CLEAN = $other
    $report = & $Script 'q' -Conversation $other -WorkDir $work -OutDir (New-OutDir); $code = $LASTEXITCODE
    $r = Invoke-Fake @{ Conversation = $other }
    $env:FAKE_AGY_FAIL_CLEAN = $null
    Test-Case 'clean error leaves the run successful' ($code -eq 0 -and $report -match '^agy run: status=SUCCESS exit=0 ' -and
        $report -match '(?m)^note: .*still saved.*fake clean failed' -and $report.Contains("follow up with -Conversation $other") -and
        $r.conversation_deleted -is [bool] -and -not $r.conversation_deleted -and (Test-Path -LiteralPath "$brain\$other")) "exit=$code"
    Set-Content -LiteralPath "$db\$other.db" 'still here'
    $report = & $Script 'q' -Conversation $other -WorkDir $work -OutDir (New-OutDir); $code = $LASTEXITCODE
    $r = Invoke-Fake @{ Conversation = $other }
    Test-Case 'database still present protects the conversation and transcript' ($code -eq 0 -and $report -match '^agy run: status=SUCCESS exit=0 ' -and
        $report.Contains("conversation: $other  (follow up with -Conversation $other)") -and $report.Contains("delete: -DeleteConversation $other") -and
        $report -notmatch '(?m)^conversation: deleted' -and $report -match '(?m)^note: .*still saved.*clean exited 0.*\.db still exists' -and
        $r.conversation_deleted -is [bool] -and -not $r.conversation_deleted -and (Test-Path -LiteralPath "$brain\$other")) "exit=$code"

    # Delete-only checks the whole list before starting any process, even for a flag in a later entry.
    $null = Read-CleanLog
    $aId, $bId = [guid]::NewGuid().ToString(), [guid]::NewGuid().ToString()
    $marks = Join-Path $t 'validation'; $null = New-Item -ItemType Directory $marks
    $env:FAKE_AGY_START_DIR = $marks
    try {
        $threw = $false
        try { $null = & $Script -DeleteConversation $aId, '--older-than' } catch { $threw = $_.Exception.Message -match 'UUID' }
        Test-Case 'delete-only rejects an invalid id before any clean' ($threw -and -not (Read-CleanLog)) ''
        $accepted = @(foreach ($case in @(@{ Prompt = 'q' }, @{ PromptFile = "$briefs\review.md" }, @{ Json = $true }, @{ KeepConversation = $true }, @{ WorkDir = $work })) {
            try { $null = & $Script -DeleteConversation $aId @case; $case.Keys } catch { }
        })
        Test-Case 'delete-only refuses briefs and run options before starting agy' (-not $accepted -and -not (Get-ChildItem -LiteralPath $marks)) "accepted=$accepted"
    } finally { $env:FAKE_AGY_START_DIR = $null }
    $null = New-Item -ItemType Directory "$brain\$aId", "$brain\$bId"
    $env:FAKE_AGY_FAIL_CLEAN = $aId
    $lines = @(& $Script -DeleteConversation $aId, $bId); $code = $LASTEXITCODE
    $env:FAKE_AGY_FAIL_CLEAN = $null
    $calls = @(Read-CleanLog)
    Test-Case 'delete-only continues after a failed clean' ($code -eq 3 -and $lines.Count -eq 2 -and
        $lines[0] -match "^$($aId): failed.*fake clean failed" -and $lines[0] -notmatch 'still saved' -and $lines[1] -eq "$($bId): deleted" -and
        ($calls -join ',') -ceq "conversations clean --yes $aId,conversations clean --yes $bId" -and
        (Test-Path -LiteralPath "$brain\$aId") -and -not (Test-Path -LiteralPath "$brain\$bId")) "exit=$code lines=$lines"
    $bId = [guid]::NewGuid().ToString()
    $lines = @(& $Script -DeleteConversation "$aId,$bId"); $code = $LASTEXITCODE
    Test-Case 'delete-only takes comma-separated ids' ($code -eq 0 -and ($lines -join ',') -eq "$($aId): deleted,$($bId): deleted" -and
        -not (Test-Path -LiteralPath "$brain\$aId")) "exit=$code lines=$lines"

    # An empty or blank brief throws before agy starts, given inline or as a file. PowerShell itself refuses an empty
    # -Prompt, in the language of the system.
    [IO.File]::WriteAllText("$briefs\empty.md", ''); [IO.File]::WriteAllText("$briefs\blank.md", "  `r`n `t`n")
    $accepted = @(foreach ($case in @(@{ Prompt = '' }, @{ Prompt = '   ' }, @{ PromptFile = "$briefs\empty.md" }, @{ PromptFile = "$briefs\blank.md" })) {
        $threw = $false
        try { $null = & $Script -WorkDir $work -OutDir (New-OutDir) @case }
        catch { $threw = $_.Exception -is [Management.Automation.ParameterBindingException] -or $_.Exception.Message -match 'is empty' }
        if (-not $threw) { "$($case.Keys) '$($case.Values)'" }
    })
    Test-Case 'empty or blank briefs throw' ($accepted.Count -eq 0) "accepted: $($accepted -join ', ')"

    # --- Access levels and protected folders ---
    # Each level: exactly these mode flags, agentMode and deny rules, with and without a protected folder. Paths are
    # compared without regard to case, as Windows treats them.
    $protect = Join-Path $t 'protect-me'; $null = New-Item -ItemType Directory $protect
    $p = "$protect\"
    $levels = [ordered]@{
        'ReadOnly'         = @{ Params = @{ Access = 'ReadOnly' }; Mode = ''; AgentMode = ''; Deny = 'write_file(*)|edit_file(*)|command(*)' }
        'ReadOnly+protect' = @{ Params = @{ Access = 'ReadOnly'; ProtectDir = $protect }; Mode = ''; AgentMode = ''; Deny = 'write_file(*)|edit_file(*)|command(*)' }
        'Edit'             = @{ Params = @{ Access = 'Edit' }; Mode = 'accept-edits'; AgentMode = $null; Deny = 'command(*)' }
        'Edit+protect'     = @{ Params = @{ Access = 'Edit'; ProtectDir = $protect }; Mode = 'accept-edits'; AgentMode = $null; Deny = "command(*)|write_file($p)|edit_file($p)" }
        'Auto'             = @{ Params = @{ Access = 'Auto' }; Mode = 'auto'; AgentMode = $null; Deny = $null }
        'Auto+protect'     = @{ Params = @{ Access = 'Auto'; ProtectDir = $protect }; Mode = 'auto'; AgentMode = $null; Deny = "write_file($p)|edit_file($p)" }
    }
    foreach ($name in $levels.Keys) {
        $e = $levels[$name]
        $r = Invoke-Fake $e.Params
        $s = Get-Settings $r.argv
        $mode = "$(Get-ArgValue $r.argv '--mode')"   # [string] on no output would give $null, not ''
        $sandbox = Get-ArgCount $r.argv '--sandbox'
        $deny = if ($s -and $s.permissions) { @($s.permissions.deny) -join '|' } else { $null }
        $agentMode = if ($s -and $s.Contains('agentMode')) { $s.agentMode } else { $null }
        $allow = [bool]($s -and $s.permissions -and $s.permissions.Contains('allow'))
        $ok = $null -ne $r -and $mode -ceq $e.Mode -and (Get-ArgCount $r.argv '--mode') -le 1 -and $sandbox -eq [int]($name -like 'Auto*') -and
            $deny -eq $e.Deny -and $agentMode -ceq $e.AgentMode -and -not $allow
        Test-Case "access $name" $ok "mode=$mode sandbox=$sandbox agentMode=$agentMode deny=$deny allow=$allow"
    }

    # A relative -ProtectDir resolves against the PowerShell location, not the process directory.
    Push-Location $protect
    try { $r = Invoke-Fake @{ Access = 'Edit'; ProtectDir = '.' } } finally { Pop-Location }
    $deny = @((Get-Settings $r.argv).permissions.deny)
    Test-Case 'relative ProtectDir uses PWD' ($deny -contains "write_file($p)" -and $deny -contains "edit_file($p)") "deny=$($deny -join ' ')"

    # ReadOnly ignores -ProtectDir: one that holds WorkDir, one that does not exist and an empty entry alike, and
    # passes its usual rules.
    $seen = @(foreach ($value in $t, "$t\no-such-dir", '') {
        $r = $null; try { $r = Invoke-Fake @{ ProtectDir = $value } } catch { }
        if ($r.status -eq 'SUCCESS') { @((Get-Settings $r.argv).permissions.deny) -join '|' } else { 'failed' }
    })
    Test-Case 'ReadOnly ignores ProtectDir' (($seen | Where-Object { $_ -ne 'write_file(*)|edit_file(*)|command(*)' }).Count -eq 0 -and $seen.Count -eq 3) ($seen -join ' / ')
    # WorkDir inside the protected folder, or that folder itself, leaves agy nothing it may change; a protected folder
    # that does not exist is most likely a typo. Both throw with Edit and with Auto.
    $accepted = @(foreach ($level in 'Edit', 'Auto') {
        foreach ($case in @(@{ Work = $work; Protect = $t }, @{ Work = $protect; Protect = $protect })) {
            $threw = $false; try { $null = & $Script 'q' -WorkDir $case.Work -OutDir (New-OutDir) -Access $level -ProtectDir $case.Protect } catch { $threw = $_.Exception.Message -match 'inside the protected folder' }
            if (-not $threw) { "$($level): WorkDir $($case.Work) with ProtectDir $($case.Protect)" }
        }
    })
    Test-Case 'WorkDir inside ProtectDir throws' ($accepted.Count -eq 0) "accepted: $($accepted -join ', ')"
    $accepted = @(foreach ($level in 'Edit', 'Auto') {
        $threw = $false; try { $null = & $Script 'q' -WorkDir $work -OutDir (New-OutDir) -Access $level -ProtectDir "$t\no-such-dir" } catch { $threw = $_.Exception.Message -match 'not a folder' }
        if (-not $threw) { $level }
    })
    Test-Case 'missing ProtectDir throws' ($accepted.Count -eq 0) "accepted with: $($accepted -join ', ')"
    # An empty entry, most likely a variable that came out empty, must not drop the protection without a word, with
    # Edit or Auto.
    foreach ($case in @(@{ Name = "''"; Value = '' }, @{ Name = '$null'; Value = $null }, @{ Name = 'with an empty entry'; Value = @($protect, '') })) {
        $accepted = @(foreach ($level in 'Edit', 'Auto') {
            $threw = $false
            try { $null = & $Script 'q' -WorkDir $work -OutDir (New-OutDir) -Access $level -ProtectDir $case.Value } catch { $threw = $_.Exception.Message -match 'empty entry' }
            if (-not $threw) { $level }
        })
        Test-Case "ProtectDir $($case.Name) throws" ($accepted.Count -eq 0) "accepted with: $($accepted -join ', ')"
    }

    # --- Reports ---
    # The plain report, with Chinese in the brief surviving the round trip, and response.md holding the answer.
    $o = New-OutDir
    $report = (& $Script -WorkDir $work -OutDir $o -PromptFile "$briefs\review.md") -join "`n"
    $answer = ($report -split '----- answer -----\r?\n', 2)[1]
    Test-Case 'report and UTF-8' ($report -match '^agy run: status=SUCCESS exit=0 ' -and $answer -match 'PROMPT: brief review\.md 中文') ''
    Test-Case 'response.md holds the answer' ("$answer".Trim() -and (Get-Text "$o\response.md") -ceq $answer) ''
    # A finished run's report has the conversation and token lines, and none of those kept for trouble.
    $head = ($report -split '----- answer -----', 2)[0]
    Test-Case 'report lines on success' ($head -match '(?m)^conversation: deleted\r?$' -and $head -notmatch 'follow up|(?m)^delete:' -and
        $head -match '(?m)^tokens: input=11 output=22 thinking=33\r?$' -and $head -notmatch '(?m)^(note|hint|denied|tool errors|finished_reason|error|stderr):') ($head -replace '\r?\n', ' / ')
    # The run's folder: events.jsonl holds agy's whole stream (init, steps, result), result.json agy's result alone.
    $o = New-OutDir
    $null = & $Script 'q' -WorkDir $work -OutDir $o
    $events = @("$(Get-Text "$o\events.jsonl")" -split '\r?\n' | Where-Object { $_ } | ForEach-Object { try { ($_ | ConvertFrom-Json).event } catch { 'not JSON' } })
    $saved = $null; try { $saved = Get-Text "$o\result.json" | ConvertFrom-Json } catch { }
    Test-Case 'events.jsonl and result.json' (($events -join ',') -ceq 'init,step_update,step_update,step_update,result' -and $saved.status -eq 'SUCCESS' -and
        ($saved.conversation_id -as [guid]) -and -not $saved.PSObject.Properties['conversation_deleted'] -and
        -not $saved.PSObject.Properties['event']) "events=$($events -join ','); result.json status=$($saved.status)"
    # An earlier run's answer and result in a reused folder do not pass for those of a run that gave none.
    # Nor does the earlier run's stream stay in events.jsonl: this run printed nothing on stdout.
    Set-Content -LiteralPath "$o\response.md" 'an earlier answer'
    $null = & $Script 'q' -WorkDir $work -OutDir $o -Model usage-error
    Test-Case 'no result.json without a result' (-not (Test-Path -LiteralPath "$o\result.json") -and "$(Get-Text "$o\response.md")" -eq '' -and
        (Test-Path -LiteralPath "$o\events.jsonl") -and "$(Get-Text "$o\events.jsonl")" -eq '' -and "$(Get-Text "$o\stderr.txt")" -match 'flags provided') "files: $((Get-ChildItem -LiteralPath $o -Name) -join ', '); events.jsonl: $((Get-Item -LiteralPath "$o\events.jsonl").Length) bytes"

    # With a schema, the answer is agy's structured_output exactly as agy wrote it (a time offset and a long decimal
    # would change if converted back from PowerShell objects).
    $o = New-OutDir
    $report = (& $Script 'q' -WorkDir $work -OutDir $o -Schema $schemaText) -join "`n"
    $answer = ($report -split '----- answer -----\r?\n', 2)[1]
    $expected = '{"when":"2026-12-14T00:00:00+05:00","n":0.1000000000000000000001,"text":"中文"}'
    Test-Case 'schema answer as agy wrote it' ($answer -ceq $expected -and (Get-Text "$o\response.md") -ceq $expected) "answer=$answer"

    # agy failing in report mode: a report all the same, with agy's exit code and the lines that explain; without a
    # result, stderr explains.
    $failures = [ordered]@{
        'usage error'   = @{ Prompt = 'q'; Params = @{ Model = 'usage-error' }; Exit = 2; Status = 'none'; Text = @('stderr: flags provided but not defined') }
        'bad schema'    = @{ Prompt = 'q'; Params = @{ Schema = '{"type":"array"}' }; Exit = 1; Status = 'none'; Text = @('stderr: Error: invalid --json-schema') }
        'unknown model' = @{ Prompt = 'q'; Params = @{ Model = 'unknown' }; Exit = 1; Status = 'ERROR'; Text = @('error: invalid model selection') }
        'crash'         = @{ Prompt = 'CRASH q'; Params = @{}; Exit = -1073741819; Status = 'none'; Text = @('hint: agy printed no result') }
        # Not agy's JSON object: a bare value counts as no result, so stderr is shown whatever it says; so does an
        # array, even one holding a result.
        'bare value'    = @{ Prompt = 'SCALAR q'; Params = @{}; Exit = 1; Status = 'none'; Text = @('stderr: something went wrong') }
        'array'         = @{ Prompt = 'ARRAY q'; Params = @{}; Exit = 0; Status = 'none'; Text = @('hint: agy printed no result') }
        # A JSON object without agy's status and conversation_id (another process's log line) is not a result either.
        'log line only' = @{ Prompt = 'LOGONLY q'; Params = @{}; Exit = 1; Status = 'none'; Text = @('hint: agy printed no result') }
        # Nothing at all with exit code 0: no result, not a refused action.
        'silent exit 0' = @{ Prompt = 'SILENT q'; Params = @{}; Exit = 0; Status = 'none'; Text = @('hint: agy printed no result. Its stderr was empty too.') }
        'quota'         = @{ Prompt = 'QUOTA q'; Params = @{}; Exit = 3; Status = 'ERROR'; Text = @("`nfinished_reason: error", "`nerror: quota exhausted", "`nstderr: AGY_ERROR: ", "`nhint: this looks like an exhausted quota") }
        'timeout'       = @{ Prompt = 'TIMEOUT q'; Params = @{}; Exit = 3; Status = 'ERROR'; Text = @('finished_reason: print_timeout', 'partial answer') }
        'refused action' = @{ Prompt = 'DENIED q'; Params = @{}; Exit = 0; Status = 'SUCCESS'; Text = @("`ndenied: write_file (Write File)", "`ntool errors: write_file (denied)", "`nhint: agy finished without an answer") }
        # No result after part of an answer: the answer is the text streamed, each step's pieces joined and the steps
        # apart, without the other process's line between them.
        'cut off mid-answer' = @{ Prompt = 'CUTOFF q'; Params = @{}; Exit = -1073741819; Status = 'none'; Text = @("`nnote: agy gave no final answer", "`nhint: agy printed no result: it rejected its arguments or ended abnormally", "----- answer -----`npartial one, partial two`n`nsecond step") }
        # A result without an answer after agy said something first: that text, with the tool calls that failed on the
        # way, "(denied)" only on those a deny rule refused (one that failed otherwise says "Permission denied" too).
        'no final answer' = @{ Prompt = 'NOANSWER q'; Params = @{}; Exit = 0; Status = 'SUCCESS'; Text = @("`ntool errors: write_file (denied) x2, run_command (denied), read_file, list_dir`n", "`nnote: agy gave no final answer", "`nhint: agy finished without an answer", "----- answer -----`nI will write the file first.") }
    }
    $null = Read-CleanLog
    foreach ($name in $failures.Keys) {
        $c = $failures[$name]; $params = $c.Params
        try { $report = (& $Script $c.Prompt -WorkDir $work -OutDir (New-OutDir) @params) -join "`n"; $code = $LASTEXITCODE }
        catch { $report = "threw: $($_.Exception.Message)"; $code = $null }
        $report = $report -replace '\r\n', "`n"
        $missing = @($c.Text | Where-Object { -not $report.Contains($_) })
        $ok = $report -match "^agy run: status=$($c.Status) exit=$($c.Exit) " -and $missing.Count -eq 0 -and $report -match '(?m)^saved: ' -and $code -eq $c.Exit
        # Even when the result never arrived, init named the conversation that can be continued or removed.
        if ($name -in 'quota', 'timeout', 'refused action', 'cut off mid-answer', 'no final answer') {
            $ok = $ok -and $report -match '(?m)^conversation: ([\da-f-]{36})  \(follow up with -Conversation \1\)$' -and
                $report.Contains("delete: -DeleteConversation $($Matches[1])")
        }
        Test-Case "report on $name" $ok "exit=$code; missing: $((@($missing) -replace '\n', '') -join ', '); $((($report -split '\n') | Select-Object -First 4) -join ' / ')"
    }
    $calls = @(Read-CleanLog)
    Test-Case 'failures and runs without a final answer never clean' (-not $calls) "$calls"
    $global:LASTEXITCODE = 0   # the code checked must be this call's, not the crash check's above
    try { $report = (& $Script -WorkDir $work -OutDir (New-OutDir) -PromptFile "$briefs\review.md", "$briefs\crash.md") -join "`n"; $code = $LASTEXITCODE }
    catch { $report = "threw: $($_.Exception.Message)"; $code = $null }
    Test-Case 'batch report with a crash' ($report -match '^agy batch: 2 runs in parallel' -and $report -match 'review=exit 0' -and $report -match 'crash=exit -1073741819' -and $code -eq -1073741819) "exit=$code"
    # A notice on stderr is shown, and both outputs are kept: stdout as result.json, stderr as stderr.txt.
    $o = New-OutDir
    $report = (& $Script 'NOTICE q' -WorkDir $work -OutDir $o) -join "`n"
    $saved = $null; try { $saved = Get-Text "$o\result.json" | ConvertFrom-Json } catch { }
    Test-Case 'stderr notice shown and saved' ($report -match '(?m)^stderr: warning: fake notice' -and "$(Get-Text "$o\stderr.txt")".Trim() -ceq 'warning: fake notice' -and
        $saved.status -eq 'SUCCESS' -and $saved.response -match 'PROMPT: NOTICE q') "stderr.txt: $("$(Get-Text "$o\stderr.txt")".Trim()); result.json status: $($saved.status)"
    # A bare value on stdout is no result in -Json mode either: the stand-in object carries it.
    $j = @(& $Script 'SCALAR q' -WorkDir $work -OutDir (New-OutDir) -Json); $code = $LASTEXITCODE
    $parsed = $null; try { $parsed = $j[0] | ConvertFrom-Json } catch { }
    Test-Case 'json with a bare value' ($j.Count -eq 1 -and $parsed.exit_code -eq 1 -and $parsed.stdout -ceq '12345' -and $code -eq 1) "exit=$code json=$($j -join ' ')"
    # So is an object that is not agy's result: the stand-in carries it rather than passing it off as agy's.
    $j = @(& $Script 'LOGONLY q' -WorkDir $work -OutDir (New-OutDir) -Json); $code = $LASTEXITCODE
    $parsed = $null; try { $parsed = $j[0] | ConvertFrom-Json } catch { }
    # Its lines have an "event" key, one of them even "result", but neither is one of agy's events.
    Test-Case 'json with an object that is not a result' ($j.Count -eq 1 -and $parsed.exit_code -eq 1 -and $code -eq 1 -and
        $parsed.stdout -ceq "{`"event`":`"listening`",`"msg`":`"fake: listening on port 8080`"}`n{`"event`":`"result`",`"msg`":`"fake: no result object`"}") "exit=$code json=$($j -join ' ')"
    # Without a result, the stand-in carries the text agy streamed, and in stdout only what was not one of agy's events.
    $j = @(& $Script 'CUTOFF q' -WorkDir $work -OutDir (New-OutDir) -Json); $code = $LASTEXITCODE
    $parsed = $null; try { $parsed = $j[0] | ConvertFrom-Json } catch { }
    Test-Case 'json stand-in carries the streamed text' ($j.Count -eq 1 -and $code -eq -1073741819 -and $parsed.exit_code -eq -1073741819 -and
        $parsed.partial_response -ceq "partial one, partial two`n`nsecond step" -and $parsed.stdout -ceq '{"level":"info","msg":"fake: a log line between the events"}') "exit=$code json=$($j -join ' ')"
    # An answer that is only a date stays the text agy wrote, in the report, response.md and -Json alike.
    $o = New-OutDir
    $report = (& $Script 'DATEONLY q' -WorkDir $work -OutDir $o) -join "`n"
    $answer = ($report -split '----- answer -----\r?\n', 2)[1]
    $j = @(& $Script 'DATEONLY q' -WorkDir $work -OutDir (New-OutDir) -Json)
    Test-Case 'answer that is only a date' ($answer -ceq '2026-12-14T00:00:00+05:00' -and (Get-Text "$o\response.md") -ceq $answer -and
        $j.Count -eq 1 -and $j[0].Contains('"response":"2026-12-14T00:00:00+05:00"')) "answer=$answer"
    # Among other stderr lines, the report shows the notices only, the first four of them.
    $report = (& $Script 'NOISY q' -WorkDir $work -OutDir (New-OutDir)) -join "`n"
    Test-Case 'stderr notices picked out' ($report -match '(?m)^stderr: warning: w1 \| warning: w2 \| warning: w3 \| warning: w4\r?$') "$(@($report -split '\r?\n') -match '^stderr:')"
    # Keys that differ only in case (PowerShell objects refuse them) do not lose the result.
    $report = (& $Script 'CASEKEYS q' -WorkDir $work -OutDir (New-OutDir)) -join "`n"
    Test-Case 'keys that differ in case' ($report -match '^agy run: status=SUCCESS exit=0 ' -and $report -match 'PROMPT: CASEKEYS q') "$((($report -split '\r?\n') | Select-Object -First 2) -join ' / ')"

    # --- Finding agy ---
    # Without AGY_EXE, agy is looked for on PATH, then in %LOCALAPPDATA%\agy\bin. Copies of the fake named agy.exe
    # report their own path, so each check sees which one ran; the real agy is out of reach of both.
    $onPath = Join-Path $t 'path-bin'; $local = Join-Path $t 'localappdata'
    $null = New-Item -ItemType Directory $onPath, "$local\agy\bin"
    Copy-Item -LiteralPath $env:AGY_EXE "$onPath\agy.exe"; Copy-Item -LiteralPath $env:AGY_EXE "$local\agy\bin\agy.exe"
    $savedPath, $savedLocal = $env:PATH, $env:LOCALAPPDATA
    try {
        $env:AGY_EXE = $null
        $env:PATH = "$onPath;$(Join-Path $env:WINDIR 'System32')"; $env:LOCALAPPDATA = $local
        $viaPath = Invoke-Fake
        $env:PATH = Join-Path $env:WINDIR 'System32'
        $viaLocal = Invoke-Fake
    } finally {
        $env:PATH, $env:LOCALAPPDATA = $savedPath, $savedLocal
        $env:AGY_EXE = Join-Path $t "$fakeName.exe"
    }
    Test-Case 'agy found on PATH first' ($viaPath.status -eq 'SUCCESS' -and $viaPath.exe -eq "$onPath\agy.exe") "ran: $($viaPath.exe)"
    Test-Case 'agy found in LOCALAPPDATA' ($viaLocal.status -eq 'SUCCESS' -and $viaLocal.exe -eq "$local\agy\bin\agy.exe") "ran: $($viaLocal.exe)"

    # agy missing: exit code 127 and the report's usual lines, as one report or a batch's blocks; with -Json still
    # JSON, one line per brief and nothing else. Each code is reset first, so a call that sets none cannot pass on
    # the one before.
    $savedPath, $savedLocal = $env:PATH, $env:LOCALAPPDATA
    try {
        $env:AGY_EXE = Join-Path $t 'no-such-agy.exe'
        $env:PATH = Join-Path $env:WINDIR 'System32'
        $env:LOCALAPPDATA = Join-Path $t 'empty-localappdata'
        $global:LASTEXITCODE = 0; $r = @(& $Script 'q' -WorkDir $work -OutDir (New-OutDir)); $code1 = $LASTEXITCODE
        $global:LASTEXITCODE = 0; $j1 = @(& $Script 'q' -WorkDir $work -OutDir (New-OutDir) -Json); $code2 = $LASTEXITCODE
        $global:LASTEXITCODE = 0; $j2 = @(& $Script -WorkDir $work -OutDir (New-OutDir) -Json -PromptFile "$briefs\review.md", "$briefs\review-2.md"); $code3 = $LASTEXITCODE
        $global:LASTEXITCODE = 0; $rb = @(& $Script -WorkDir $work -OutDir (New-OutDir) -PromptFile "$briefs\review.md", "$briefs\review-2.md"); $code4 = $LASTEXITCODE
    } finally {
        $env:PATH, $env:LOCALAPPDATA = $savedPath, $savedLocal
        $env:AGY_EXE = Join-Path $t "$fakeName.exe"
    }
    # One text, as any report: a caller that keeps it in a variable gets a string either way.
    Test-Case 'agy missing: report' ($code1 -eq 127 -and $r.Count -eq 1 -and $r[0] -match '^agy run: status=none exit=127 ' -and $r[0] -match '(?m)^hint: agy was not found') "exit=$code1 objects=$($r.Count) report=$($r -join ' / ')"
    $parsed = $null; try { $parsed = $j1[0] | ConvertFrom-Json } catch { }
    Test-Case 'agy missing: json' ($code2 -eq 127 -and $j1.Count -eq 1 -and $parsed.exit_code -eq 127 -and
        $parsed.conversation_deleted -is [bool] -and -not $parsed.conversation_deleted) "exit=$code2 json=$($j1 -join ' ')"
    $missing = @($j2 | ForEach-Object { $parts = $_ -split "`t", 2; if ($parts.Count -eq 2 -and $(try { ($parts[1] | ConvertFrom-Json).exit_code } catch { 0 }) -eq 127) { $parts[0] } })
    Test-Case 'agy missing: json batch' ($code3 -eq 127 -and $j2.Count -eq 2 -and ($missing -join ',') -eq 'review,review-2') "exit=$code3 lines=$($j2 -join ' / ')"
    $text = ($rb -join "`n") -replace '\r\n', "`n"
    $blocks = @(foreach ($label in 'review', 'review-2') { if ($text -match "(?m)^===== $label =====\nagy run: status=none exit=127 [^\n]*\nhint: agy was not found") { $label } })
    Test-Case 'agy missing: batch report' ($code4 -eq 127 -and $rb.Count -eq 1 -and $text -match '^agy batch: 2 runs in parallel' -and ($blocks -join ',') -eq 'review,review-2') "exit=$code4 objects=$($rb.Count) report=$($rb -join ' / ')"

    # --- Processes ---
    # Briefs larger than the pipe buffer (about 4 KB) must not hold up the runs after them: every fake starts before
    # the first one begins to read its prompt, which each does only after waiting 3 s. Written in turn, each brief
    # would hold up the next start until its fake began to read.
    $big = foreach ($n in 1..3) { $f = "$briefs\big-$n.md"; [IO.File]::WriteAllText($f, "big $n " + ('x' * 8192)); $f }
    $env:FAKE_AGY_READ_DELAY_MS = '3000'
    try { $j = @(& $Script -WorkDir $work -OutDir (New-OutDir) -Json -PromptFile $big) } finally { $env:FAKE_AGY_READ_DELAY_MS = $null }
    $timing = @($j | ForEach-Object { try { ($_ -split "`t", 2)[1] | ConvertFrom-Json } catch { } } |
        Where-Object { $_.status -eq 'SUCCESS' -and $_.started -and $_.reading })
    $lastStart = ($timing | Measure-Object started -Maximum).Maximum
    $firstRead = ($timing | Measure-Object reading -Minimum).Minimum
    Test-Case 'large briefs start together' ($timing.Count -eq 3 -and $lastStart -lt $firstRead) "runs timed=$($timing.Count); last start to first read: $([math]::Round(($firstRead - $lastStart) / 1e7, 2)) s"

    # An error while collecting the results ends the runs still going. A folder named result.json makes the first
    # run's result impossible to write while the second run (SLEEP) is still busy: the error must be that one. Each
    # fake leaves a file when it starts, and goes on only once both have, so the first cannot end before the second is
    # up, however slowly that one starts; both files show that the second one was running.
    Set-Content -LiteralPath "$briefs\fast.md" 'fast brief' -Encoding utf8
    Set-Content -LiteralPath "$briefs\slow.md" 'SLEEP slow brief' -Encoding utf8
    $o = New-OutDir; $null = New-Item -ItemType Directory -Force "$o\fast\result.json"
    $marks = Join-Path $t 'started'; $null = New-Item -ItemType Directory $marks
    $env:FAKE_AGY_START_DIR = $marks; $env:FAKE_AGY_AWAIT_STARTED = '2'
    $threw = $false
    try { $null = & $Script -WorkDir $work -OutDir $o -PromptFile "$briefs\fast.md", "$briefs\slow.md" } catch { $threw = $_.Exception.Message -match 'result\.json' }
    finally { $env:FAKE_AGY_START_DIR = $env:FAKE_AGY_AWAIT_STARTED = $null }
    $left = Wait-NoFake
    $began = @(Get-ChildItem -LiteralPath $marks -Filter '*.started').Count
    Test-Case 'error ends running agy' ($threw -and $began -eq 2 -and $left -eq 0) "threw=$threw started=$began left=$left"
    Stop-Fakes

    # A process agy started can inherit agy's output and outlive it (SPAWNTALK leaves one holding stdout for 10
    # minutes). The run is collected a few seconds after agy exits all the same, with what agy printed. What else
    # comes out on stdout is kept in events.jsonl but does not hide the result: here a JSON line before agy's result,
    # an earlier result event (agy's own, the last, must win), text with no line end that agy's result line then
    # follows on the same line (that line starting with another key), and after agy has exited lines from that process
    # that each name a result: a result event without a result object, a result object outside an event, and result
    # events whose object lacks a conversation_id, or has a null status or a number for a conversation_id.
    $o = New-OutDir
    $wait = [Diagnostics.Stopwatch]::StartNew()
    $report = (& $Script 'SPAWNTALK q' -WorkDir $work -OutDir $o) -join "`n"; $code = $LASTEXITCODE
    $seconds = [math]::Round($wait.Elapsed.TotalSeconds, 1)
    Stop-Fakes
    $saved = "$(Get-Text "$o\events.jsonl")"
    $result = $null; try { $result = Get-Text "$o\result.json" | ConvertFrom-Json } catch { }
    Test-Case 'output held open by a leftover process' ($code -eq 0 -and $report -match '^agy run: status=SUCCESS exit=0 ' -and $report -match '(?m)^note: agy''s output stayed open' -and
        $report -match 'PROMPT: SPAWNTALK q' -and ($result.conversation_id -as [guid]) -and $saved.Contains('a line before the result') -and $saved.Contains('an earlier result') -and
        $saved.Contains('text with no line end') -and $saved.Contains('lines after agy exited') -and $seconds -lt 20) "exit=$code after $seconds s; events.jsonl: $((@($saved -split '\r?\n' | Where-Object { $_ }) | ForEach-Object { $_.Substring(0, [math]::Min(40, $_.Length)) }) -join ' | ')"
    $j = @(& $Script 'SPAWNTALK q' -WorkDir $work -OutDir (New-OutDir) -Json); $code = $LASTEXITCODE
    Stop-Fakes
    $parsed = $null; try { $parsed = $j[0] | ConvertFrom-Json } catch { }
    Test-Case 'json beside other output' ($code -eq 0 -and $j.Count -eq 1 -and $parsed.status -eq 'SUCCESS' -and $parsed.response -match 'PROMPT: SPAWNTALK q') "exit=$code lines=$($j.Count) status=$($parsed.status)"
    # With a schema, the answer is still agy's structured_output exactly as written, taken from agy's line alone.
    $o = New-OutDir
    $report = (& $Script 'SPAWNTALK q' -WorkDir $work -OutDir $o -Schema $schemaText) -join "`n"
    Stop-Fakes
    $answer = ($report -split '----- answer -----\r?\n', 2)[1]
    Test-Case 'schema answer beside other output' ($answer -ceq $expected -and (Get-Text "$o\response.md") -ceq $expected) "answer=$answer"

    # Stopping the pipeline, which is what Ctrl+C does, ends agy at once together with the processes it started, and
    # does so even while agy has not read a large prompt yet.
    $stopCases = [ordered]@{
        'stop ends agy and its children' = @{ Prompt = 'SPAWN SLEEP q'; File = $null; Delay = $null; Count = 2 }
        'stop while the prompt waits'    = @{ Prompt = $null; File = "$briefs\big-1.md"; Delay = '15000'; Count = 1 }
    }
    foreach ($name in $stopCases.Keys) {
        $c = $stopCases[$name]
        Stop-Fakes   # counting starts from none
        $env:FAKE_AGY_READ_DELAY_MS = $c.Delay
        $ps = [PowerShell]::Create()
        try {
            $null = $ps.AddCommand($Script).AddParameter('WorkDir', $work).AddParameter('OutDir', (New-OutDir))
            if ($c.File) { $null = $ps.AddParameter('PromptFile', @($c.File)) } else { $null = $ps.AddParameter('Prompt', $c.Prompt) }
            $null = $ps.BeginInvoke()
            $wait = [Diagnostics.Stopwatch]::StartNew()
            while (@(Get-Process -Name $fakeName -ErrorAction SilentlyContinue).Count -lt $c.Count -and $wait.ElapsedMilliseconds -lt 10000) { Start-Sleep -Milliseconds 50 }
            $started = @(Get-Process -Name $fakeName -ErrorAction SilentlyContinue).Count -eq $c.Count
            Start-Sleep -Milliseconds 300
            $wait.Restart()
            $stopped = $ps.BeginStop($null, $null).AsyncWaitHandle.WaitOne(5000)
            $stopMs = $wait.ElapsedMilliseconds
            $left = Wait-NoFake
            Test-Case $name ($started -and $stopped -and $left -eq 0) "started=$started stopped=$stopped after $stopMs ms, left=$left"
        } finally {
            $env:FAKE_AGY_READ_DELAY_MS = $null
            Stop-Fakes
            $ps.Dispose()
        }
    }

    # events.jsonl and stderr.txt are written as agy prints and can be read while it runs, so a long run can be
    # followed; stopping the pipeline then still ends agy, and what it printed stays.
    Stop-Fakes
    $o = New-OutDir
    # The folder holds an earlier run's answer and result, which must not pass for this run's: it is stopped before it
    # would write its own.
    $null = New-Item -ItemType Directory -Force $o
    Set-Content -LiteralPath "$o\response.md" 'an earlier answer'
    Set-Content -LiteralPath "$o\result.json" '{"status":"SUCCESS","conversation_id":"earlier"}'
    $ps = [PowerShell]::Create()
    try {
        $null = $ps.AddCommand($Script).AddParameter('Prompt', 'NOTICE SLEEP q').AddParameter('WorkDir', $work).AddParameter('OutDir', $o)
        $null = $ps.BeginInvoke()
        $wait = [Diagnostics.Stopwatch]::StartNew(); $seen = ''; $errSeen = ''
        while ($wait.ElapsedMilliseconds -lt 10000) {
            $seen = "$(Get-Content -LiteralPath "$o\events.jsonl" -Raw -ErrorAction SilentlyContinue)"
            $errSeen = "$(Get-Content -LiteralPath "$o\stderr.txt" -Raw -ErrorAction SilentlyContinue)"
            if ($seen.Contains('streamed before the wait') -and $errSeen.Contains('fake notice')) { break }
            Start-Sleep -Milliseconds 100
        }
        $running = @(Get-Process -Name $fakeName -ErrorAction SilentlyContinue).Count -eq 1
        $stopped = $ps.BeginStop($null, $null).AsyncWaitHandle.WaitOne(5000)
        $left = Wait-NoFake
        $after = "$(Get-Text "$o\events.jsonl")"
        $earlier = @('response.md', 'result.json' | Where-Object { Test-Path -LiteralPath "$o\$_" })
        Test-Case 'events written while agy runs' ($running -and $seen.Contains('"event":"init"') -and $seen.Contains('streamed before the wait') -and
            $errSeen.Contains('fake notice') -and $stopped -and $left -eq 0 -and $after.Contains('streamed before the wait') -and -not $earlier) "running=$running seen=$($seen.Length) chars stderr=$($errSeen.Trim()) stopped=$stopped left=$left earlier files left: $($earlier -join ', ')"
    } finally {
        Stop-Fakes
        $ps.Dispose()
    }
    # A file for the stream that cannot be created stops the script before agy starts. A run started first would be
    # killed before it could leave a mark, so agy's file is held open without sharing instead: starting it fails with
    # an error of its own, and the error must be the one about events.jsonl.
    $o = New-OutDir; $null = New-Item -ItemType Directory -Force "$o\events.jsonl"
    $message = ''
    $lock = [IO.File]::Open($env:AGY_EXE, 'Open', 'Read', 'None')
    try { $null = & $Script 'q' -WorkDir $work -OutDir $o } catch { $message = $_.Exception.Message }
    finally { $lock.Dispose() }
    Test-Case 'unwritable events file stops before agy starts' ($message -match 'events\.jsonl') "error: $message"

    # Without -OutDir, run folders in %TEMP%\agy-runs from more than a week ago go, an eight-day-old one included;
    # everything else stays, six-day-old and hour-old runs included.
    $tmp = Join-Path $t 'tmp'
    $savedTmp, $savedTemp = $env:TMP, $env:TEMP
    $env:TMP = $tmp; $env:TEMP = $tmp
    try {
        $root = Join-Path $tmp 'agy-runs'
        $old = (Get-Date).AddDays(-10); $hour = (Get-Date).AddHours(-1)
        $six = (Get-Date).AddDays(-6); $eight = (Get-Date).AddDays(-8)
        $stamp = $old.ToString('yyyyMMdd-HHmmss')
        $cases = [ordered]@{   # name = last change, kept?
            "$stamp-aaaaaa" = $old, $false
            "$stamp-bbbbbb" = (Get-Date), $true
            ((Get-Date).ToString('yyyyMMdd-HHmmss') + '-cccccc') = $old, $true
            ($hour.ToString('yyyyMMdd-HHmmss') + '-dddddd') = $hour, $true
            ($six.ToString('yyyyMMdd-HHmmss') + '-eeeeee') = $six, $true
            ($eight.ToString('yyyyMMdd-HHmmss') + '-ffffff') = $eight, $false
            "$stamp-zzzzzz" = $old, $true
            'notes' = $old, $true
        }
        foreach ($name in $cases.Keys) {
            $d = New-Item -ItemType Directory -Force (Join-Path $root $name)
            Set-Content (Join-Path $d 'prompt.md') 'x'
            $d.LastWriteTime = $cases[$name][0]
        }
        $usedTemp = [IO.Path]::GetTempPath().TrimEnd('\')
        $null = & $Script 'q' -WorkDir $work
        $wrong = @(foreach ($name in $cases.Keys) { if ((Test-Path (Join-Path $root $name)) -ne $cases[$name][1]) { $name } })
        $fresh = @(Get-ChildItem $root -Directory | Where-Object Name -notin $cases.Keys)
        Test-Case 'old run folders cleaned' ($usedTemp -eq $tmp -and $wrong.Count -eq 0 -and $fresh.Count -eq 1) "temp=$usedTemp wrong=$($wrong -join ',') new=$($fresh.Count)"
    } finally {
        $env:TMP = $savedTmp; $env:TEMP = $savedTemp
    }

    if ($Slow) {
        # An agy that outlives -TimeoutMinutes 1 and the 3 minutes' grace is killed with the process it started: exit
        # code 124, about 4 minutes in. What it had streamed is the answer, and says so.
        $wait = [Diagnostics.Stopwatch]::StartNew()
        try { $report = (& $Script 'SPAWN HANG q' -WorkDir $work -OutDir (New-OutDir) -TimeoutMinutes 1) -join "`n"; $code = $LASTEXITCODE }
        catch { $report = "threw: $($_.Exception.Message)"; $code = $null }
        $seconds = [int]$wait.Elapsed.TotalSeconds
        $left = Wait-NoFake
        Test-Case 'hard limit kills agy' ($code -eq 124 -and $report -match '^agy run: status=none exit=124 ' -and $report -match 'was killed; the answer below is only what it had streamed' -and
            $report -match '(?m)^delete: -DeleteConversation ' -and
            $report -match '----- answer -----\r?\nstreamed before the wait' -and $seconds -ge 235 -and $seconds -le 300 -and $left -eq 0) "exit=$code after $seconds s, left=$left"
    }

    $results
    $fails = @($results | Where-Object { $_ -like 'FAIL*' }).Count
    "--- $($results.Count - $fails) passed, $fails failed ($Script)"
} finally {
    $env:AGY_EXE = $savedEnv.AGY_EXE
    $env:AGY_DATA_DIR = $savedEnv.AGY_DATA_DIR
    $env:FAKE_AGY_CLEAN_LOG = $savedEnv.FAKE_AGY_CLEAN_LOG
    $env:FAKE_AGY_FAIL_CLEAN = $savedEnv.FAKE_AGY_FAIL_CLEAN
    $env:FAKE_AGY_READ_DELAY_MS = $savedEnv.FAKE_AGY_READ_DELAY_MS
    $env:FAKE_AGY_START_DIR = $savedEnv.FAKE_AGY_START_DIR
    $env:FAKE_AGY_AWAIT_STARTED = $savedEnv.FAKE_AGY_AWAIT_STARTED
    # A check that failed half-way can leave a fake running, which would also keep this folder from being removed.
    $wait = [Diagnostics.Stopwatch]::StartNew()
    while (($stray = @(Get-Process -Name $fakeName -ErrorAction SilentlyContinue)).Count -and $wait.ElapsedMilliseconds -lt 5000) {
        $stray | Stop-Process -Force -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 100
    }
    # Windows can hold a file for a moment after the process that used it is gone.
    for ($try = 0; (Test-Path -LiteralPath $t) -and $try -lt 10; $try++) {
        Remove-Item -LiteralPath $t -Recurse -Force -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $t) { Start-Sleep -Milliseconds 200 }
    }
}
exit $fails
