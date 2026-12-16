#requires -Version 7.3
# Offline tests for Invoke-Codex.ps1 against fake-codex.js: no model calls, no Codex quota, about ten seconds.
# Everything they write goes to a new folder under %TEMP%, removed at the end. Needs node.exe and git.exe on PATH.
# Run: pwsh -NoProfile -File run-fake-tests.ps1 [-Script <an installed Invoke-Codex.ps1>]
param(
    # The script under test. Default: the copy in this repository folder.
    [string]$Script = (Join-Path $PSScriptRoot '..\codex\scripts\Invoke-Codex.ps1')
)
$ErrorActionPreference = 'Stop'
foreach ($tool in 'node.exe', 'git.exe') {
    if (-not (Get-Command $tool -CommandType Application -ErrorAction Ignore)) { throw "$tool was not found on PATH; these tests need it." }
}
$wrapper = (Resolve-Path -LiteralPath $Script).ProviderPath
$fake = Join-Path $PSScriptRoot 'fake-codex.js'
$root = Join-Path ([IO.Path]::GetTempPath()) ('codex-skill-tests-' + [guid]::NewGuid().ToString('N').Substring(0, 6))
$work = Join-Path $root 'work dir'
$extra = Join-Path $root 'extra dir'
$codexHome = Join-Path $root 'codex home'
$repo = Join-Path $root 'repo'
$log = Join-Path $root 'fake-log.json'
$null = New-Item -ItemType Directory -Force -Path $work, $extra, $codexHome, $repo
Set-Content -LiteralPath (Join-Path $codexHome 'config.toml') -Value @'
model = "x"
[mcp_servers]
[mcp_servers.alpha]
command = "a"
[mcp_servers.alpha.env]
K = "v"
[mcp_servers.beta-x]
command = "b"
[mcp_servers."two words"]
command = "c"
'@
git init -q $repo
Set-Content -LiteralPath (Join-Path $repo 'f.txt') -Value 'x'
git -C $repo add -A
git -C $repo -c user.name=test -c user.email=test@example.invalid commit -qm init

$envNames = 'CODEX_EXE', 'CODEX_HOME', 'FAKE_CODEX_MODE', 'FAKE_CODEX_LOG', 'FAKE_CODEX_TOUCH', 'FAKE_CODEX_PIDFILE', 'FAKE_CODEX_FAIL_IF'
$savedEnv = @{}; foreach ($n in $envNames) { $savedEnv[$n] = [Environment]::GetEnvironmentVariable($n) }
$env:CODEX_EXE = $fake; $env:CODEX_HOME = $codexHome; $env:FAKE_CODEX_LOG = $log
$script:pass = 0; $script:fail = 0

function Test-That([string]$Name, [bool]$Ok, [string]$Detail = '') {
    if ($Ok) { $script:pass++; "PASS $Name" } else { $script:fail++; "FAIL $Name $Detail" }
}
function Get-After($List, [string]$Flag) {
    $i = [array]::IndexOf(@($List), $Flag)
    if ($i -ge 0 -and $i + 1 -lt @($List).Count) { @($List)[$i + 1] }
}
function Invoke-Wrapper([string]$Mode, [hashtable]$Params) {
    $env:FAKE_CODEX_MODE = $Mode
    Remove-Item -LiteralPath $log -ErrorAction Ignore
    $out = & $wrapper @Params 2>&1 | Out-String
    $code = $LASTEXITCODE
    $got = if (Test-Path -LiteralPath $log) { Get-Content -LiteralPath $log -Raw -Encoding utf8 | ConvertFrom-Json }
    [pscustomobject]@{ Out = $out; Code = $code; Log = $got }
}

try {
    $brief = Join-Path $root 'brief one.md'
    Set-Content -LiteralPath $brief -Value "Count things.`n中文说明" -Encoding utf8

    $r = Invoke-Wrapper ok @{ PromptFile = $brief; WorkDir = $work; OutDir = (Join-Path $root 'o1') }
    $a = @($r.Log.args)
    Test-That 'defaults: exit 0, SUCCESS' ($r.Code -eq 0 -and $r.Out -match 'status=SUCCESS') $r.Out
    Test-That 'defaults: gpt-6.3-astra at ultra' ((Get-After $a '-m') -eq 'gpt-6.3-astra' -and $a -contains 'model_reasoning_effort="ultra"')
    Test-That 'defaults: approval_policy="never" arrives with its quotes' ($a -contains 'approval_policy="never"')
    Test-That 'defaults: read-only sandbox, -C keeps the space in the path' ((Get-After $a '--sandbox') -eq 'read-only' -and (Get-After $a '-C') -eq $work)
    Test-That 'defaults: MCP servers turned off by bare name only' ($a -contains 'mcp_servers.alpha.enabled=false' -and $a -contains 'mcp_servers.beta-x.enabled=false' -and -not ($a -match 'env\.enabled|two words'))
    Test-That 'defaults: a note names the MCP server left on' ($r.Out -match 'stayed on: two words')
    Test-That 'defaults: session kept (no --ephemeral), --json and -o set' ($a -notcontains '--ephemeral' -and $a -contains '--json' -and (Get-After $a '-o') -eq (Join-Path $root 'o1\response.md') -and $a[-1] -eq '-')
    Test-That 'defaults: brief and run conditions arrive on stdin intact' ($r.Log.stdin -match 'Count things' -and $r.Log.stdin -match '中文说明' -and $r.Log.stdin -match 'sandbox is read-only')
    Test-That 'defaults: Codex starts in -WorkDir' ($r.Log.cwd -eq $work)
    Test-That 'defaults: thread, tokens and work lines' ($r.Out -match 'thread: 01aaaaaa' -and $r.Out -match 'tokens: input=1000 \(cached 600\) output=50 reasoning=20' -and $r.Out -match 'work: command_execution=2 \(1 failed\)')
    Test-That 'defaults: answer printed, Chinese intact' ($r.Out -match '----- answer -----' -and $r.Out -match 'FAKE-ANSWER' -and $r.Out -match 'line two 中文')
    Test-That 'defaults: run folder holds prompt, events, answer, summary' ((@('prompt.md', 'events.jsonl', 'response.md', 'summary.json') | Where-Object { -not (Test-Path (Join-Path $root "o1\$_")) }).Count -eq 0)

    $r = Invoke-Wrapper ok @{ Prompt = 'Edit it.'; WorkDir = $work; Access = 'Write'; AddDir = $extra; Network = $true; ProtectRepo = $repo; OutDir = (Join-Path $root 'o2') }
    $a = @($r.Log.args)
    Test-That 'write: workspace-write, --add-dir, network' ((Get-After $a '--sandbox') -eq 'workspace-write' -and (Get-After $a '--add-dir') -eq $extra -and $a -contains 'sandbox_workspace_write.network_access=true')
    Test-That 'write: run conditions name the roots and the protected checkout' ($r.Log.stdin -match [regex]::Escape($work) -and $r.Log.stdin -match ('Never write to ' + [regex]::Escape($repo)))
    Test-That 'write: protect check reports unchanged' ($r.Out -match 'protect: unchanged')

    $env:FAKE_CODEX_TOUCH = Join-Path $repo 'touched.txt'
    $r = Invoke-Wrapper write @{ Prompt = 'Edit it.'; WorkDir = $work; Access = 'Write'; ProtectRepo = $repo; OutDir = (Join-Path $root 'o3') }
    Test-That 'protect: a write into the checkout is reported' ($r.Out -match 'protect: CHANGED' -and $r.Out -match 'now  \?\? touched\.txt') $r.Out
    Test-That 'protect: the file change is listed' ($r.Out -match 'files: add .*touched\.txt')
    $r = Invoke-Wrapper ok @{ Prompt = 'Review it.'; WorkDir = $repo; ProtectRepo = $repo; OutDir = (Join-Path $root 'o15') }
    Test-That 'read-only: the protected checkout itself may be the work folder' ($r.Code -eq 0 -and $r.Out -match 'protect: unchanged') $r.Out

    $repo2 = Join-Path $root 'repo2'
    git init -q $repo2
    Set-Content -LiteralPath (Join-Path $repo2 'f.txt') -Value 'first'
    git -C $repo2 add -A
    git -C $repo2 -c user.name=test -c user.email=test@example.invalid commit -qm init
    git -C $repo2 mv f.txt g.txt
    Add-Content -LiteralPath (Join-Path $repo2 'g.txt') -Value 'second'
    Set-Content -LiteralPath (Join-Path $repo2 '中文 名.txt') -Value 'x'
    $env:FAKE_CODEX_TOUCH = Join-Path $repo2 'g.txt'
    $r = Invoke-Wrapper write @{ Prompt = 'Edit it.'; WorkDir = $work; Access = 'Write'; ProtectRepo = $repo2; OutDir = (Join-Path $root 'o17') }
    Test-That 'protect: a further edit to a renamed, already modified file is reported' ($r.Out -match 'protect: CHANGED' -and $r.Out -match 'now  RM g\.txt \(from f\.txt\)') $r.Out
    $env:FAKE_CODEX_TOUCH = Join-Path $repo2 '中文 名.txt'
    $r = Invoke-Wrapper write @{ Prompt = 'Edit it.'; WorkDir = $work; Access = 'Write'; ProtectRepo = $repo2; OutDir = (Join-Path $root 'o18') }
    Test-That 'protect: a path with Chinese characters and a space is read correctly' ($r.Out -match 'protect: CHANGED' -and $r.Out -match 'now  \?\? 中文 名\.txt') $r.Out

    $r = Invoke-Wrapper fail @{ Prompt = 'x'; WorkDir = $work; OutDir = (Join-Path $root 'o4') }
    Test-That 'failure: exit 3, FAILED' ($r.Code -eq 3 -and $r.Out -match 'status=FAILED')
    Test-That 'failure: error and stderr shown, URL masked' ($r.Out -match 'error: turn failed: model overloaded' -and $r.Out -match 'stderr: .*<url>' -and $r.Out -notmatch 'example\.invalid')

    $pidFile = Join-Path $root 'grandchild.pid'
    $env:FAKE_CODEX_PIDFILE = $pidFile
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $r = Invoke-Wrapper hang @{ Prompt = 'x'; WorkDir = $work; TimeoutMinutes = 0.05; OutDir = (Join-Path $root 'o5') }
    $sw.Stop()
    $grandchild = if (Test-Path -LiteralPath $pidFile) { [int](Get-Content -LiteralPath $pidFile) } else { 0 }
    Test-That 'timeout: exit 124 within 20 s' ($r.Code -eq 124 -and $r.Out -match 'status=TIMEOUT' -and $sw.Elapsed.TotalSeconds -lt 20) "$($sw.Elapsed.TotalSeconds)s"
    Test-That 'timeout: the whole process tree is gone' ($grandchild -gt 0 -and -not (Get-Process -Id $grandchild -ErrorAction Ignore))
    Test-That 'timeout: hint offers -Resume with the thread id' ($r.Out -match '-Resume 01aaaaaa')

    $schema = '{"type":"object","properties":{"verdict":{"type":"string"},"count":{"type":"integer"}},"required":["verdict","count"],"additionalProperties":false}'
    $r = Invoke-Wrapper schema @{ Prompt = 'x'; WorkDir = $work; Schema = $schema; OutDir = (Join-Path $root 'o6') }
    $res = Get-Content -LiteralPath (Join-Path $root 'o6\result.json') -Raw -ErrorAction Ignore | ConvertFrom-Json
    Test-That 'schema: --output-schema passed, result.json written' ($r.Code -eq 0 -and (Get-After @($r.Log.args) '--output-schema') -eq (Join-Path $root 'o6\schema.json') -and $res.count -eq 2)
    $r = Invoke-Wrapper badjson @{ Prompt = 'x'; WorkDir = $work; Schema = $schema; OutDir = (Join-Path $root 'o7') }
    Test-That 'schema: an answer that is not JSON fails' ($r.Code -eq 3 -and $r.Out -match 'not valid JSON')

    $r = Invoke-Wrapper noanswer @{ Prompt = 'x'; WorkDir = $work; OutDir = (Join-Path $root 'o8') }
    Test-That 'no answer: exit 3 with a note' ($r.Code -eq 3 -and $r.Out -match 'no final answer')
    Set-Content -LiteralPath (Join-Path $root 'o8\response.md') -Value 'STALE'
    (Get-Item -LiteralPath (Join-Path $root 'o8\response.md')).IsReadOnly = $true
    $r = Invoke-Wrapper noanswer @{ Prompt = 'x'; WorkDir = $work; OutDir = (Join-Path $root 'o8') }
    Test-That 'reused -OutDir: an old answer, even a read-only one, is not taken for the new one' ($r.Code -eq 3 -and $r.Out -notmatch 'STALE')
    Push-Location -LiteralPath $root
    try { $r = Invoke-Wrapper ok @{ Prompt = 'x'; WorkDir = $work; OutDir = 'relative out' } } finally { Pop-Location }
    Test-That 'relative -OutDir resolves against the PowerShell location' ($r.Code -eq 0 -and (Test-Path -LiteralPath (Join-Path $root 'relative out\response.md')))
    $r = Invoke-Wrapper noofile @{ Prompt = 'x'; WorkDir = $work; OutDir = (Join-Path $root 'o9') }
    Test-That 'answer taken from events when -o wrote nothing' ($r.Code -eq 0 -and $r.Out -match 'FAKE-ANSWER' -and $r.Out -match 'last message from events')

    $r = Invoke-Wrapper ok @{ Prompt = 'more'; WorkDir = $work; Resume = '01aaaaaa-0000-7000-8000-000000000001'; OutDir = (Join-Path $root 'o10') }
    $a = @($r.Log.args)
    Test-That 'resume: exec resume <id>, sandbox through -c' ($a[0] -eq 'exec' -and $a[1] -eq 'resume' -and $a[2] -eq '01aaaaaa-0000-7000-8000-000000000001' -and $a -contains 'sandbox_mode="read-only"')
    Test-That 'resume: no options that resume rejects' ($a -cnotcontains '-C' -and $a -notcontains '--color' -and $a -notcontains '--sandbox' -and $r.Code -eq 0)

    $brief2 = Join-Path $root 'brief two.md'
    Set-Content -LiteralPath $brief2 -Value 'Second brief.'
    $env:FAKE_CODEX_FAIL_IF = 'Second brief'
    $r = Invoke-Wrapper ok @{ PromptFile = $brief, $brief2; WorkDir = $work; OutDir = (Join-Path $root 'o11') }
    $env:FAKE_CODEX_FAIL_IF = $null
    Test-That 'batch: a folder per brief and a batch line' ((Test-Path (Join-Path $root 'o11\brief one\response.md')) -and (Test-Path (Join-Path $root 'o11\brief two\events.jsonl')) -and $r.Out -match 'codex batch: brief one exit=0 .*brief two exit=3')
    Test-That 'batch: exit code is the worst one' ($r.Code -eq 3)
    $odd = Join-Path $root 'odd'
    $null = New-Item -ItemType Directory -Force -Path $odd
    $oddBriefs = (Join-Path $odd '...md'), (Join-Path $odd 'work.md'), (Join-Path $odd 'work..md')
    foreach ($f in $oddBriefs) { Set-Content -LiteralPath $f -Value 'Brief.' }
    $r = Invoke-Wrapper ok @{ PromptFile = $oddBriefs; WorkDir = $work; OutDir = (Join-Path $root 'o16\inner') }
    $made = (@(Get-ChildItem -LiteralPath (Join-Path $root 'o16\inner') -Directory).Name | Sort-Object) -join ','
    Test-That 'batch: odd brief names get distinct folders inside -OutDir' ($r.Code -eq 0 -and $made -eq 'brief,work,work-2' -and -not (Test-Path -LiteralPath (Join-Path $root 'o16\prompt.md'))) $made

    $r = Invoke-Wrapper ok @{ Prompt = 'x'; WorkDir = $work; Json = $true; OutDir = (Join-Path $root 'o12') }
    $j = $r.Out | ConvertFrom-Json
    Test-That 'json: one object with status, thread and answer' ($r.Code -eq 0 -and $j.status -eq 'SUCCESS' -and $j.thread_id -like '01aaaaaa*' -and $j.answer -match 'FAKE-ANSWER')

    $r = Invoke-Wrapper ok @{ Prompt = 'x'; WorkDir = $work; WithMcp = $true; OutDir = (Join-Path $root 'o13') }
    Test-That '-WithMcp: no MCP overrides' (-not (@($r.Log.args) -match '^mcp_servers\.'))

    $env:CODEX_EXE = Join-Path $root 'missing.js'
    $r = Invoke-Wrapper ok @{ Prompt = 'x'; WorkDir = $work; OutDir = (Join-Path $root 'o14') }
    $env:CODEX_EXE = $fake
    Test-That 'codex missing: exit 127, NOT_FOUND' ($r.Code -eq 127 -and $r.Out -match 'NOT_FOUND')

    $empty = Join-Path $root 'empty.md'
    Set-Content -LiteralPath $empty -Value ''
    $bad = [ordered]@{
        'both -Prompt and -PromptFile'      = @{ Prompt = 'x'; PromptFile = $brief; WorkDir = $work }
        '-AddDir without Write'             = @{ Prompt = 'x'; AddDir = $extra; WorkDir = $work }
        '-Network without Write'            = @{ Prompt = 'x'; Network = $true; WorkDir = $work }
        '-WorkDir inside -ProtectRepo'      = @{ Prompt = 'x'; Access = 'Write'; WorkDir = $repo; ProtectRepo = $repo }
        '-Resume with two briefs'           = @{ PromptFile = $brief, $brief2; Resume = 'abc'; WorkDir = $work }
        'empty -Resume'                     = @{ Prompt = 'x'; Resume = ''; WorkDir = $work }
        'empty -ProtectRepo'                = @{ Prompt = 'x'; ProtectRepo = ''; WorkDir = $work }
        'empty brief file'                  = @{ PromptFile = $empty; WorkDir = $work }
        'schema without type object'        = @{ Prompt = 'x'; Schema = '{"type":"array"}'; WorkDir = $work }
        '-ProtectRepo that is not a repo'   = @{ Prompt = 'x'; ProtectRepo = $extra; WorkDir = $work }
        '-OutDir inside -ProtectRepo'       = @{ Prompt = 'x'; ProtectRepo = $repo; WorkDir = $work; OutDir = (Join-Path $repo 'out') }
        '-AddDir overlapping -ProtectRepo'  = @{ Prompt = 'x'; Access = 'Write'; AddDir = $repo; ProtectRepo = $repo; WorkDir = $work }
        '-WorkDir containing -ProtectRepo'  = @{ Prompt = 'x'; Access = 'Write'; WorkDir = $root; ProtectRepo = $repo }
    }
    foreach ($case in $bad.Keys) {
        $params = $bad[$case]
        Remove-Item -LiteralPath $log -ErrorAction Ignore
        $threw = $false
        try { $null = & $wrapper @params 2>&1 } catch { $threw = $true }
        Test-That "bad arguments ($case) throw before Codex starts" ($threw -and -not (Test-Path -LiteralPath $log))
    }
    Test-That 'a refused -OutDir left nothing in the checkout' (-not (Test-Path -LiteralPath (Join-Path $repo 'out')))
} finally {
    foreach ($n in $envNames) { [Environment]::SetEnvironmentVariable($n, $savedEnv[$n]) }
    Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue
}
"$($script:pass) passed, $($script:fail) failed"
exit [int]($script:fail -gt 0)
