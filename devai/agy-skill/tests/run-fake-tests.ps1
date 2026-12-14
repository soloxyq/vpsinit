#requires -Version 7.2
# Regression checks for Invoke-Agy.ps1 against a fake agy (built from fake-agy.cs, echoes its arguments and the
# brief), so no Gemini quota is used:
#   pwsh -NoProfile -File .\run-fake-tests.ps1 [-Script <path to Invoke-Agy.ps1>]
# Without -Script it tests the copy in ..\agy. Everything it builds and writes goes to a new folder under %TEMP%,
# removed at the end. Needs csc.exe from .NET Framework 4, which Windows 10 and 11 include.
# Exit code: the number of failed checks.
param([string]$Script = (Join-Path $PSScriptRoot '..\agy\scripts\Invoke-Agy.ps1'))
$ErrorActionPreference = 'Stop'
$Script = (Resolve-Path -LiteralPath $Script).ProviderPath
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc -PathType Leaf)) { throw "csc.exe from .NET Framework 4 was not found at $csc" }
$id = [guid]::NewGuid().ToString('N').Substring(0, 8)
$t = Join-Path ([IO.Path]::GetTempPath()) "agy-wrapper-tests-$id"
$null = New-Item -ItemType Directory $t
$savedAgyExe = $env:AGY_EXE
$fails = 1
try {
    # A name of its own for this run's fake, so T13 and T14 count and stop only its processes, not another run's.
    $env:AGY_EXE = Join-Path $t "fake-agy-$id.exe"
    $null = & $csc /nologo "/out:$env:AGY_EXE" (Join-Path $PSScriptRoot 'fake-agy.cs')
    if ($LASTEXITCODE) { throw 'Could not compile fake-agy.cs' }
    $work = Join-Path $t 'work'; $briefs = Join-Path $t 'briefs'; $out = Join-Path $t 'out'
    foreach ($d in $work, $briefs, $out) { $null = New-Item -ItemType Directory $d }
    $null = New-Item -ItemType Directory "$briefs\sub"
    foreach ($f in 'review.md', 'review-2.md', 'sub\review.md') { Set-Content -LiteralPath "$briefs\$f" "brief $f 中文" -Encoding utf8 }
    $results = [Collections.Generic.List[string]]::new()
    function Test-Case([string]$Name, [bool]$Ok, [string]$Detail) {
        $results.Add(('{0} {1}{2}' -f $(if ($Ok) { 'PASS' } else { 'FAIL' }), $Name, $(if ($Detail) { " -- $Detail" } else { '' })))
    }

    # T1 three briefs whose names collide get three distinct output folders: sub\review.md collides with review,
    # then with review-2, and ends up in review-3.
    $o = "$out\t1"
    $null = & $Script -WorkDir $work -OutDir $o -PromptFile "$briefs\review.md", "$briefs\review-2.md", "$briefs\sub\review.md"
    $folders = @(Get-ChildItem $o -Directory | ForEach-Object Name | Sort-Object)
    $prompts = @($folders | ForEach-Object { (Get-Content "$o\$_\prompt.md" -Raw).Trim() })
    Test-Case 'labels unique' (($folders -join ',') -eq 'review,review-2,review-3' -and @($prompts | Select-Object -Unique).Count -eq 3) "folders=$($folders -join ','); prompts=$($prompts -join ' / ')"

    # T2 -Json, one brief, success: one line of valid JSON.
    $j = @(& $Script -WorkDir $work -OutDir "$out\t2" -Json -PromptFile "$briefs\review.md")
    $parsed = $null; try { $parsed = $j[0] | ConvertFrom-Json } catch { }
    Test-Case 'json single success' ($j.Count -eq 1 -and $parsed.status -eq 'SUCCESS' -and $LASTEXITCODE -eq 0) "lines=$($j.Count) exit=$LASTEXITCODE"

    # T3 -Json, one brief, agy fails: still one line of valid JSON carrying exit code and stderr.
    $j = @(& $Script -WorkDir $work -OutDir "$out\t3" -Json -Model fail -PromptFile "$briefs\review.md")
    $code = $LASTEXITCODE
    $parsed = $null; try { $parsed = $j[0] | ConvertFrom-Json } catch { }
    Test-Case 'json single failure' ($j.Count -eq 1 -and $parsed.exit_code -eq 1 -and $parsed.stderr -match 'unknown model' -and $code -eq 1) "lines=$($j.Count) exit=$code json=$($j[0])"

    # T4 -Json, several briefs: label<TAB>json per brief, each JSON valid.
    $j = @(& $Script -WorkDir $work -OutDir "$out\t4" -Json -PromptFile "$briefs\review.md", "$briefs\review-2.md")
    $okLines = @($j | Where-Object { $parts = $_ -split "`t", 2; $parts.Count -eq 2 -and ($(try { ($parts[1] | ConvertFrom-Json).status } catch { '' }) -eq 'SUCCESS') })
    Test-Case 'json batch' ($j.Count -eq 2 -and $okLines.Count -eq 2) "lines=$($j.Count) ok=$($okLines.Count)"

    # T5 -Conversation: empty or blank throws; a real id reaches agy.
    foreach ($id in '', '   ') {
        $threw = $false; try { $null = & $Script 'q' -WorkDir $work -OutDir "$out\t5" -Conversation $id } catch { $threw = $_.Exception.Message -match 'Conversation is empty' }
        Test-Case "conversation '$id' throws" $threw ''
    }
    $r = & $Script 'q' -WorkDir $work -OutDir "$out\t5b" -Conversation 'abc-123'
    Test-Case 'conversation id passed' ([bool]($r -match '--conversation abc-123')) ''
    $r = & $Script 'q' -WorkDir $work -OutDir "$out\t5c"
    Test-Case 'no conversation flag by default' (-not ($r -match '--conversation')) ''

    # T6 a relative -ProtectDir resolves against the PowerShell location, not the process directory.
    $protect = Join-Path $t 'protect-me'; $null = New-Item -ItemType Directory $protect
    Push-Location $protect
    try { $r = & $Script 'q' -WorkDir $work -OutDir "$out\t6" -Access Edit -ProtectDir '.' } finally { Pop-Location }
    $rule = 'write_file(' + ($protect + '\').Replace('\', '\\')   # as written inside the --settings JSON
    Test-Case 'relative ProtectDir uses PWD' ([bool](($r -join "`n").Contains($rule))) "looked for $rule"

    # T7 ReadOnly ignores -ProtectDir, even when it contains WorkDir.
    $threw = $false; try { $r = & $Script 'q' -WorkDir $work -OutDir "$out\t7" -ProtectDir $t } catch { $threw = $true }
    Test-Case 'ReadOnly ignores ProtectDir' (-not $threw -and -not (($r -join "`n") -match 'write_file\([A-Za-z]:')) ''

    # T8 Edit refuses a WorkDir inside a protected folder.
    $threw = $false; try { $null = & $Script 'q' -WorkDir $work -OutDir "$out\t8" -Access Edit -ProtectDir $t } catch { $threw = $_.Exception.Message -match 'inside the protected folder' }
    Test-Case 'Edit WorkDir inside ProtectDir throws' $threw ''

    # T9 Edit refuses a -ProtectDir that does not exist (likely a typo).
    $threw = $false; try { $null = & $Script 'q' -WorkDir $work -OutDir "$out\t9" -Access Edit -ProtectDir "$t\no-such-dir" } catch { $threw = $_.Exception.Message -match 'not a folder' }
    Test-Case 'missing ProtectDir throws' $threw ''

    # T10 the plain report, with Chinese in the brief surviving the round trip.
    $r = (& $Script -WorkDir $work -OutDir "$out\t10" -PromptFile "$briefs\review.md") -join "`n"
    Test-Case 'report and UTF-8' ($r -match 'agy run: status=SUCCESS exit=0' -and $r -match '中文') ''

    # T11 Edit access: accept-edits mode and command(*) denied; ReadOnly: all three deny rules and empty agentMode.
    $r = (& $Script 'q' -WorkDir $work -OutDir "$out\t11" -Access Edit) -join "`n"
    Test-Case 'Edit arguments' ($r -match '--mode accept-edits' -and $r -match 'command\(\*\)' -and $r -notmatch 'write_file\(\*\)') ''
    $r = (& $Script 'q' -WorkDir $work -OutDir "$out\t11b") -join "`n"
    Test-Case 'ReadOnly arguments' ($r -match 'write_file\(\*\)' -and $r -match 'edit_file\(\*\)' -and $r -match 'command\(\*\)' -and $r -match '"agentMode":""') ''

    # T12 Auto access asks for agy's terminal sandbox and denies nothing by rule.
    $r = (& $Script 'q' -WorkDir $work -OutDir "$out\t12" -Access Auto) -join "`n"
    Test-Case 'Auto arguments' ($r -match '--mode auto --sandbox' -and $r -notmatch 'command\(\*\)') ''

    # T13 an error while collecting the results ends the runs still going. A folder named result.json makes the first
    # run's result impossible to write while the second run (SLEEP) is still busy.
    $fakeName = [IO.Path]::GetFileNameWithoutExtension($env:AGY_EXE)
    Set-Content -LiteralPath "$briefs\fast.md" 'fast brief' -Encoding utf8
    Set-Content -LiteralPath "$briefs\slow.md" 'SLEEP slow brief' -Encoding utf8
    $o = "$out\t13"; $null = New-Item -ItemType Directory -Force "$o\fast\result.json"
    $threw = $false
    try { $null = & $Script -WorkDir $work -OutDir $o -PromptFile "$briefs\fast.md", "$briefs\slow.md" } catch { $threw = $true }
    $left = @(Get-Process -Name $fakeName -ErrorAction SilentlyContinue)
    Test-Case 'error ends running agy' ($threw -and $left.Count -eq 0) "threw=$threw left=$($left.Count)"
    $left | Stop-Process -Force -ErrorAction SilentlyContinue

    # T14 stopping the pipeline, which is what Ctrl+C does, ends agy at once instead of waiting for it to finish.
    $ps = [PowerShell]::Create()
    try {
        $null = $ps.AddCommand($Script).AddParameter('Prompt', 'SLEEP q').AddParameter('WorkDir', $work).AddParameter('OutDir', "$out\t14")
        $null = $ps.BeginInvoke()
        $wait = [Diagnostics.Stopwatch]::StartNew()
        while (-not (Get-Process -Name $fakeName -ErrorAction SilentlyContinue) -and $wait.ElapsedMilliseconds -lt 10000) { Start-Sleep -Milliseconds 50 }
        $started = [bool](Get-Process -Name $fakeName -ErrorAction SilentlyContinue)
        $wait.Restart()
        $stopped = $ps.BeginStop($null, $null).AsyncWaitHandle.WaitOne(5000)
        $stopMs = $wait.ElapsedMilliseconds
        $left = @(Get-Process -Name $fakeName -ErrorAction SilentlyContinue)
        Test-Case 'stop ends running agy' ($started -and $stopped -and $left.Count -eq 0) "started=$started stopped=$stopped after $stopMs ms, left=$($left.Count)"
    } finally {
        Get-Process -Name $fakeName -ErrorAction SilentlyContinue | Stop-Process -Force
        $ps.Dispose()
    }

    # T15 without -OutDir, run folders in %TEMP%\agy-runs from more than a week ago go; everything else stays.
    $tmp = Join-Path $t 'tmp'
    $savedTmp, $savedTemp = $env:TMP, $env:TEMP
    $env:TMP = $tmp; $env:TEMP = $tmp
    try {
        $root = Join-Path $tmp 'agy-runs'
        $old = (Get-Date).AddDays(-10)
        $stamp = $old.ToString('yyyyMMdd-HHmmss')
        $cases = [ordered]@{   # name = last change, kept?
            "$stamp-aaaaaa" = $old, $false
            "$stamp-bbbbbb" = (Get-Date), $true
            ((Get-Date).ToString('yyyyMMdd-HHmmss') + '-cccccc') = $old, $true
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

    $results
    $fails = @($results | Where-Object { $_ -like 'FAIL*' }).Count
    "--- $($results.Count - $fails) passed, $fails failed ($Script)"
} finally {
    $env:AGY_EXE = $savedAgyExe
    Remove-Item -LiteralPath $t -Recurse -Force -ErrorAction SilentlyContinue
}
exit $fails
