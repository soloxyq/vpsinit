#requires -Version 7.3
# Run with: pwsh.exe -NoProfile -NonInteractive -File tests/test_win_proxy.ps1
using namespace System.Management.Automation.Language
$ErrorActionPreference = 'Stop'
$scripts = Join-Path (Split-Path -Parent $PSScriptRoot) 'WIKI\WIN_PROXY\scripts'

if (Test-Path -LiteralPath (Join-Path $scripts 'profile.ps5.ps1')) {
    throw 'profile.ps5.ps1 should be removed in PS7-only mode'
}

foreach ($file in 'profile.ps7.ps1', 'xq_common.ps1') {
    $tokens = $errors = $null
    $tree = [Parser]::ParseFile((Join-Path $scripts $file), [ref]$tokens, [ref]$errors)
    if ($errors) { throw ($errors -join [Environment]::NewLine) }
    $definitions = $tree.FindAll({ param($node) $node -is [FunctionDefinitionAst] -and $node.Name -eq 'xq_codex_update' }, $true)
    if ($file -eq 'xq_common.ps1') {
        if ($definitions.Count -ne 1) { throw 'Expected one shared xq_codex_update' }
        $update = $definitions[0]
    } elseif ($definitions.Count) {
        throw "$file overrides xq_codex_update"
    }
}

# 只运行 $PROFILE 模板末尾的两条加载语句，避开控制台编码和 oh-my-posh 初始化
& {
    $tree = [Parser]::ParseFile((Join-Path $scripts 'profile.ps7.ps1'), [ref]$null, [ref]$null)
    $dir = [IO.Directory]::CreateTempSubdirectory('xq-profile-').FullName
    try {
        [IO.File]::WriteAllText("$dir\profile.ps1", (($tree.EndBlock.Statements | Select-Object -Last 2).Extent.Text -join "`n"))
        [IO.File]::WriteAllText("$dir\xq_common.ps1", "function xq_same { 'common' }")
        foreach ($expected in 'common', 'local') {
            if ($expected -eq 'local') { [IO.File]::WriteAllText("$dir\xq_local.ps1", "function xq_same { 'local' }") }
            $actual = & { . "$dir\profile.ps1"; xq_same }
            if ($actual -cne $expected) { throw "xq_local.ps1 加载顺序错误: 预期 $expected，实际 $actual" }
        }
    } finally { Remove-Item -LiteralPath $dir -Recurse -Force }
    Write-Output 'PASS $PROFILE 模板最后加载 xq_local.ps1，缺少时照常运行'
}

# 1. Test proxy env / timezone / culture toggle and snapshot restore in xq_common.ps1
& {
    . (Join-Path $scripts 'xq_common.ps1')
    $priorSnapshot = Get-Variable -Name XqSavedEnv -Scope Global -ErrorAction SilentlyContinue
    if ($priorSnapshot) { $priorValue = $priorSnapshot.Value }
    $savedVars = @{}
    foreach ($k in 'HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY','TZ') {
        $savedVars[$k] = [Environment]::GetEnvironmentVariable($k, 'Process')
    }
    $origCulture = [Threading.Thread]::CurrentThread.CurrentCulture
    $origUICulture = [Threading.Thread]::CurrentThread.CurrentUICulture
    try {
        Remove-Variable -Name XqSavedEnv -Scope Global -ErrorAction SilentlyContinue
        foreach ($k in $savedVars.Keys) { Remove-Item "Env:\$k" -ErrorAction SilentlyContinue }
        $env:TZ = 'UTC'
        xq_proxyon -proxyPort 7890 6>$null
        xq_proxyon -proxyPort 3066 6>$null
        if ($env:HTTP_PROXY -ne 'http://127.0.0.1:3066' -or $env:ALL_PROXY -ne 'http://127.0.0.1:3066' -or
            $env:NO_PROXY -notmatch '172\.16\.0\.0/12' -or $env:TZ -ne 'PST8PDT' -or
            [Threading.Thread]::CurrentThread.CurrentCulture.Name -ne 'en-US') {
            throw 'xq_proxyon failed to apply expected proxy/TZ/culture'
        }
        xq_proxyoff 6>$null
        foreach ($k in 'HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY') {
            if (Test-Path "Env:\$k") { throw "xq_proxyoff leaked $k" }
        }
        if ($env:TZ -ne 'UTC' -or
            [Threading.Thread]::CurrentThread.CurrentCulture.Name -ne $origCulture.Name -or
            (Get-Variable -Name XqSavedEnv -Scope Global -ErrorAction SilentlyContinue)) {
            throw "xq_proxyoff failed to restore snapshot (TZ=$($env:TZ))"
        }
        Remove-Item Env:\TZ -ErrorAction SilentlyContinue
        xq_proxyon 6>$null
        xq_proxyoff 6>$null
        if (Test-Path Env:\TZ) { throw 'xq_proxyoff left empty TZ when originally unset' }
        Write-Output 'PASS xq_setproxy / xq_proxyon / xq_proxyoff snapshot & restore'
    } finally {
        foreach ($k in $savedVars.Keys) {
            [Environment]::SetEnvironmentVariable($k, ($savedVars[$k] ?? [NullString]::Value), 'Process')
        }
        [Threading.Thread]::CurrentThread.CurrentCulture = $origCulture
        [Threading.Thread]::CurrentThread.CurrentUICulture = $origUICulture
        if ($priorSnapshot) { $global:XqSavedEnv = $priorValue }
        else { Remove-Variable -Name XqSavedEnv -Scope Global -ErrorAction SilentlyContinue }
    }
}

# 2. Test Format-XqDiagnostic preserves normal URLs/errors while redacting credentials
& {
    $fmtAst = $update.Find({ param($n) $n -is [FunctionDefinitionAst] -and $n.Name -eq 'Format-XqDiagnostic' }, $true)
    . ([scriptblock]::Create($fmtAst.Extent.Text))

    $plain1 = Format-XqDiagnostic 'Request to https://releases.openai.com/codex/channels/latest failed: 502 Bad Gateway'
    if ($plain1 -notmatch 'https://releases\.openai\.com/.*502 Bad Gateway') { throw "Over-redacted URL status: $plain1" }
    $plain2 = Format-XqDiagnostic 'Unexpected token } in JSON? Check daemon port 3066'
    if ($plain2 -notmatch 'Unexpected token \} in JSON\? Check daemon port 3066') { throw "Over-redacted token/?: $plain2" }
    $plain3 = Format-XqDiagnostic "Retry?`r`nhttps://example.invalid:3066`n502 Bad Gateway"
    if ($plain3 -ne 'Retry? https://example.invalid:3066 502 Bad Gateway') { throw "Over-redacted multiline status: $plain3" }
    $plain4 = Format-XqDiagnostic "https://example.invalid:3066`r`nRetry?`n502 Bad Gateway"
    if ($plain4 -ne 'https://example.invalid:3066 Retry? 502 Bad Gateway') { throw "Over-redacted question after URL: $plain4" }

    $sec1 = Format-XqDiagnostic "https://user:myPass123@proxy.local:3066/api?token=SECRET_Q&a=1 failed: 407"
    if ($sec1 -match 'myPass123|SECRET_Q' -or $sec1 -notmatch 'failed: 407') { throw "URL credential redaction failed: $sec1" }
    $sec2 = Format-XqDiagnostic "header Authorization: Bearer`r`nsk-live-abcdef123456"
    if ($sec2 -match 'sk-live-abcdef123456') { throw "Bearer/sk redaction failed: $sec2" }
    $samples = @{
        Json = '{"access_token":"PRIVATE_VALUE"}'
        EscapedJson = '{\"access_token\":\"PRIVATE_VALUE\"}'
        Environment = 'OPENAI_API_KEY=PRIVATE_VALUE'
        Cookie = 'Cookie: a=1; b=2; session=PRIVATE_VALUE'
        Multiline = "Authorization: Bearer abcdef`r`nPRIVATE_VALUE"
        Query = "GET https://example.invalid/?token=abc`r`nPRIVATE_VALUE"
        EmptyQueryLine = "GET https://example.invalid/path?`r`nsig=PRIVATE_VALUE"
        RelativeEmptyQuery = "GET /codex/channels/latest?`r`nsig=PRIVATE_VALUE"
        RelativeFileEmptyQuery = "GET latest.json?`r`nsig=PRIVATE_VALUE"
        WrappedPathEmptyQuery = "GET https://releases.example.invalid/very/long/download/`r`n  subpath/file?`r`n  sig=PRIVATE_VALUE"
        WrappedSlashFileEmptyQuery = "GET https://releases.example.invalid/very/long/download/`r`n  manifest.json?`r`n  PRIVATE_VALUE"
        WrappedMidWordEmptyQuery = "GET https://releases.example.invalid/very/long/download/manif`r`n  est.json?`r`n  sig=PRIVATE_VALUE"
        QueryWithAt = "GET https://example.invalid?`r`nsig=a@PRIVATE_VALUE"
        WrappedScheme = "https:`r`n//user:PRIVATE_VALUE@example.invalid/"
        WrappedSchemeSlashes = "https:/`r`n  /user:PRIVATE_VALUE@example.invalid/"
        GluedWrappedScheme = "HTTP 502https:`r`n//user:PRIVATE_VALUE@example.invalid/"
        GluedWrappedSchemeSlashes = "-https:/`r`n/user:PRIVATE_VALUE@example.invalid/"
        WrappedName = "https://PRIVATE_VALUE`n:user@example.invalid/"
        WrappedPassword = "https://user:`r`n  PRIVATE_VALUE@example.invalid/"
        WrappedSeparator = "https://user:PRIVATE_VALUE`n@example.invalid/"
    }
    foreach ($kind in $samples.Keys) {
        if ((Format-XqDiagnostic $samples[$kind]) -match 'PRIVATE_VALUE') { throw "$kind credential exposed" }
    }
    $long = Format-XqDiagnostic ('error https://user:PRIVATE_VALUE' + ('x' * 4096) + '@example.invalid/ 407')
    if ($long -match 'PRIVATE_VALUE' -or $long -notmatch '407') { throw 'URL truncated before redaction' }
    # 长主机名后没有 @、长串字母数字里没有冒号时，脱敏必须保持线性。旧写法分别要数秒。
    foreach ($text in ('connect https://' + ('a' * 26) + ' failed'), ('x' * 100000)) {
        $clock = [Diagnostics.Stopwatch]::StartNew()
        $null = Format-XqDiagnostic $text
        if ($clock.ElapsedMilliseconds -gt 1000) { throw "Redaction took $($clock.ElapsedMilliseconds)ms for $($text.Length) chars" }
    }
    Write-Output 'PASS Format-XqDiagnostic targeted redaction without swallowing errors'
}

# 3. Isolate only the two TCP probe statements; exercise production Install-XqCodexDaemon too.
$external = $update.Body.EndBlock.Statements | Where-Object {
    ($_ -is [AssignmentStatementAst] -and $_.Left.Extent.Text -eq '$tcp') -or
    ($_ -is [TryStatementAst] -and $_.Extent.Text -match '\$tcp\.ConnectAsync')
}
if ($external.Count -ne 2) { throw 'Cannot isolate TCP probe' }
$offline = $update.Extent.Text
foreach ($statement in $external) { $offline = $offline.Replace($statement.Extent.Text, '') }
$reachable = $true
. ([scriptblock]::Create($offline))

$temp = Join-Path ([IO.Path]::GetTempPath()) ('xq update ' + [guid]::NewGuid().ToString('N'))
$cliCmd = Join-Path $temp 'codex.cmd'
$daemonCmd = Join-Path $temp 'daemon.cmd'
$cliFile = Join-Path $temp 'codex.txt'
$daemonFile = Join-Path $temp 'daemon.txt'
$stateFile = Join-Path $temp 'state.txt'
$exitFile = Join-Path $temp 'exit.txt'
$stderrFile = Join-Path $temp 'stderr.txt'
$callsFile = Join-Path $temp 'calls.txt'

function Join-Path {
    param($Path, $ChildPath)
    if ($ChildPath -eq 'current\bin\codex.exe') { return $daemonCmd }
    Microsoft.PowerShell.Management\Join-Path -Path $Path -ChildPath $ChildPath
}

function npm.cmd {
    $global:LASTEXITCODE = 0
    switch ($args[0]) {
        'prefix' { return $temp }
        'view' { return $fixture.NpmVersion }
        'install' {
            if ($args -notcontains '@openai/codex@0.178.0') { throw "Wrong npm target $args" }
            $fixture.Events += 'cli'
            if ($fixture.NpmFails) { $global:LASTEXITCODE = 1; return }
            [IO.File]::WriteAllText($cliFile, 'codex-cli 0.178.0')
            [IO.File]::WriteAllText($cliCmd, $script:currentShim, [Text.Encoding]::ASCII)
        }
        default { throw "Unexpected npm command $args" }
    }
}

function Invoke-RestMethod {
    param($Uri)
    switch ($Uri) {
        'https://releases.openai.com/codex/channels/latest' {
            $fixture.Events += 'OpenAI'
            switch ($fixture.Primary) {
                'error' { throw 'offline' }
                'missing' { return @{name='release'} }
                'invalid' { return @{tag_name='rust-v0.179.0-beta.1'} }
                'leading zero' { return @{tag_name='rust-v0.177.04'} }
            }
        }
        'https://api.github.com/repos/openai/codex/releases/latest' {
            $fixture.Events += 'GitHub'
            if ($fixture.BackupFails) { throw 'timeout' }
        }
        default { throw "Unexpected URL $Uri" }
    }
    return @{tag_name='rust-v0.177.4'}
}

function Invoke-WebRequest {
    param($Uri, $OutFile)
    switch ($Uri) {
        'https://releases.openai.com/codex/install.ps1' { $source = 'OpenAI'; $mode = $fixture.InstallerPrimary }
        'https://github.com/openai/codex/releases/latest/download/install.ps1' { $source = 'GitHub'; $mode = $fixture.InstallerBackup }
        default { throw "Unexpected installer URL $Uri" }
    }
    $fixture.Events += "dl$source"
    if ($mode -eq 'error') { throw 'download failed 502' }
    $body = @"
# source=$mode
[IO.File]::AppendAllText('$($callsFile.Replace("'","''"))', 'install$source' + [Environment]::NewLine)
if (`$env:CODEX_INSTALL_DAEMON_ONLY -ne '1' -or `$env:HTTP_PROXY -ne 'http://127.0.0.1:1') { exit 42 }
[IO.File]::WriteAllText('$($daemonFile.Replace("'","''"))', 'codex-cli 0.177.4')
[IO.File]::WriteAllText('$($daemonCmd.Replace("'","''"))', [IO.File]::ReadAllText('$($cliCmd.Replace("'","''"))'), [Text.Encoding]::ASCII)
"@
    [IO.File]::WriteAllText($OutFile, $body, [Text.Encoding]::UTF8)
}

function Get-AuthenticodeSignature {
    param($LiteralPath)
    $firstLine = (Get-Content -LiteralPath $LiteralPath -TotalCount 1)
    if ($firstLine -eq '# source=unsigned') {
        return [pscustomobject]@{ Status = 'NotSigned'; SignerCertificate = $null }
    }
    $fixture.Events += 'verified'
    return [pscustomobject]@{
        Status = 'Valid'
        SignerCertificate = [pscustomobject]@{ Subject = 'CN="OpenAI, LLC", O="OpenAI, LLC", L=San Francisco, S=California, C=US' }
    }
}

function Read-Host {
    $fixture.Events += 'prompt'
    return $fixture.Answer
}

function Test-XqUpdateCase {
    param([string]$Label, [hashtable]$Settings, [switch]$UpdateNow,
          [string]$Events='OpenAI', [string]$Calls='version', [string[]]$Messages, [string]$Failure)

    $fixture = @{
        Cli='0.178.0'; NpmVersion='0.178.0'; Daemon='0.177.4'; Running='0.177.4'; After='0.177.4'
        Events=@(); Answer='n'; Status='running'; ExitCode=0; AfterExit=0; Stderr=''
        InstallerPrimary='ok'; InstallerBackup='ok'
    }
    foreach ($key in $Settings.Keys) { $fixture[$key] = $Settings[$key] }
    [IO.File]::WriteAllText($stderrFile, $fixture.Stderr)
    [IO.File]::WriteAllText($callsFile, '')
    $state = @{status=$fixture.Status; appServerVersion=$fixture.Running} | ConvertTo-Json -Compress
    if ($fixture.Stdout) { $state = $fixture.Stdout }
    [IO.File]::WriteAllText($stateFile, $state)

    $script:currentShim = @"
@echo off
if "%*"=="--version" (
    type "%~dpn0.txt"
    exit /b 0
)
>>"%~dp0calls.txt" echo %3
if "%*"=="app-server daemon restart" (
    >"%~dp0state.txt" echo {"status":"running","appServerVersion":"$($fixture.After)"}
    >"%~dp0exit.txt" echo $($fixture.AfterExit)
    exit /b 0
)
if not "%*"=="app-server daemon version" exit /b 99
type "%~dp0stderr.txt" >&2
type "%~dp0state.txt"
set /p code=<"%~dp0exit.txt"
exit /b %code%
"@
    [IO.File]::WriteAllText($exitFile, [string]$fixture.ExitCode)
    Remove-Item -LiteralPath $cliCmd, $daemonCmd, $cliFile, $daemonFile -Force -ErrorAction SilentlyContinue
    if ($null -ne $fixture.Cli) {
        [IO.File]::WriteAllText($cliFile, "codex-cli $($fixture.Cli)")
        [IO.File]::WriteAllText($cliCmd, $script:currentShim, [Text.Encoding]::ASCII)
    }
    if ($null -ne $fixture.Daemon) {
        [IO.File]::WriteAllText($daemonFile, "codex-cli $($fixture.Daemon)")
        [IO.File]::WriteAllText($daemonCmd, $script:currentShim, [Text.Encoding]::ASCII)
    }

    $savedCodexHome = $env:CODEX_HOME
    $before = @{}
    foreach ($name in 'HTTP_PROXY','CODEX_INSTALL_DAEMON_ONLY') {
        $before[$name] = [Environment]::GetEnvironmentVariable($name)
    }
    $env:CODEX_HOME = $temp
    $output = @()
    $caught = ''
    try {
        xq_codex_update -proxyHost '127.0.0.1' -proxyPort 1 -Check:(!$UpdateNow) *>&1 |
            ForEach-Object { $output += [string]$_ }
    } catch {
        $caught = $_.Exception.Message
    } finally {
        $env:CODEX_HOME = $savedCodexHome
    }
    foreach ($name in $before.Keys) {
        if ($before[$name] -cne [Environment]::GetEnvironmentVariable($name)) { throw "$Label failed to restore $name" }
    }

    $log = $output -join [Environment]::NewLine
    if ("$log $caught" -match 'PRIVATE_VALUE') { throw "$Label exposed a credential" }
    if ($fixture.ExitCode -and $log -match '正常运行|未运行') { throw "$Label reported a known state. $log" }
    $actual = [IO.File]::ReadAllLines($callsFile) -join ','
    if (($Failure -and $caught -notmatch $Failure) -or (!$Failure -and $caught)) {
        throw "$Label expected failure [$Failure], got [$caught]. $log"
    }
    if (($fixture.Events -join ',') -ne $Events -or $actual -ne $Calls) {
        throw "$Label expected [$Events] / [$Calls], got [$($fixture.Events -join ',')] / [$actual]. $log"
    }
    foreach ($message in $Messages) {
        if ($log -notmatch $message) { throw "$Label missing $message. $log" }
    }
    Write-Output "PASS $Label"
}

$null = [IO.Directory]::CreateDirectory($temp)
try {
    foreach ($mode in 'error','missing','invalid','leading zero') {
        Test-XqUpdateCase "fallback on $mode" @{Primary=$mode} -Events 'OpenAI,GitHub' -Messages '正常运行'
    }
    Test-XqUpdateCase 'both sources failed' @{Primary='missing'; BackupFails=$true; Cli='0.175.0'} `
        -UpdateNow -Events 'OpenAI,GitHub' -Calls '' -Failure 'OpenAI.*GitHub'
    Test-XqUpdateCase 'check only' @{Cli='0.175.0'; Daemon='0.177.3'; Running='0.177.2'} `
        -Messages 'CLI.*可更新','daemon.*可更新','待重启'
    Test-XqUpdateCase 'uninstalled check' @{Cli=$null; Daemon=$null} -Calls '' `
        -Messages 'CLI.*未安装.*可安装','daemon.*未安装.*可安装'
    Test-XqUpdateCase 'fresh install CLI and daemon' @{Cli=$null; Daemon=$null; Status='notRunning'} `
        -UpdateNow -Events 'OpenAI,cli,dlOpenAI,verified' -Calls 'installOpenAI,version' -Messages 'CLI.*已是最新','daemon.*已是最新','未运行'
    Test-XqUpdateCase 'installer unsigned primary falls back to GitHub' @{Daemon='0.177.3'; InstallerPrimary='unsigned'} `
        -UpdateNow -Events 'OpenAI,dlOpenAI,dlGitHub,verified' -Calls 'installGitHub,version' -Messages '正常运行'
    Test-XqUpdateCase 'installer both unsigned rejected' @{Daemon='0.177.3'; InstallerPrimary='unsigned'; InstallerBackup='unsigned'} `
        -UpdateNow -Events 'OpenAI,dlOpenAI,dlGitHub' -Calls '' -Failure '签名校验'
    Test-XqUpdateCase 'incomplete local version' @{Cli='0.177'} -Events '' -Calls '' -Failure '无法读取版本'
    Test-XqUpdateCase 'invalid npm version' @{NpmVersion='0.0178.0'} -UpdateNow -Events '' -Calls '' -Failure '查询 npm 最新版本失败'
    Test-XqUpdateCase 'incomplete running version' @{Running='0.177'} -Failure '运行中的 daemon 版本格式无效'
    Test-XqUpdateCase 'no downgrade' @{Cli='0.179.0-alpha.1+build.9'; Daemon='0.178.0'; Running='0.178.0'} `
        -UpdateNow -Messages 'CLI.*本地较新','正常运行'
    Test-XqUpdateCase 'CLI only, daemon stopped' @{Cli='0.175.0'; Status='stopped'} `
        -UpdateNow -Events 'OpenAI,cli' -Messages 'CLI\s+0\.178\.0\s+\[已是最新\]','未运行'
    Test-XqUpdateCase 'npm failure stops daemon install' @{Cli='0.175.0'; Daemon='0.177.3'; NpmFails=$true} `
        -UpdateNow -Events 'OpenAI,cli' -Calls '' -Failure 'npm 更新失败'
    Test-XqUpdateCase 'daemon only, defer restart' @{Daemon='0.177.3'; Running='0.177.3'} `
        -UpdateNow -Events 'OpenAI,dlOpenAI,verified,prompt' -Calls 'installOpenAI,version' -Messages '待重启','暂未重启'
    Test-XqUpdateCase 'confirm restart' @{Running='0.177.3'; Answer='yes'} `
        -UpdateNow -Events 'OpenAI,prompt' -Calls 'version,restart,version' -Messages '正常运行'
    Test-XqUpdateCase 'restart version mismatch' @{Running='0.177.3'; Answer='y'; After='0.177.3'} `
        -UpdateNow -Events 'OpenAI,prompt' -Calls 'version,restart,version' -Failure '重启后版本不符'
    Test-XqUpdateCase 'post-restart query failed' @{Running='0.177.3'; Answer='y'; AfterExit=8; Stderr='socket error'} `
        -UpdateNow -Events 'OpenAI,prompt' -Calls 'version,restart,version' -Failure '重启后状态查询失败.*退出码 8.*socket error'
    Test-XqUpdateCase 'stderr warning before JSON' @{Stderr='warning'} -Messages '正常运行'
    Test-XqUpdateCase 'unknown state, redacted stderr' @{ExitCode=7; Stderr="socket error: Bearer`r`nPRIVATE_VALUE"} `
        -Messages '运行状态未知','退出码 7','socket error','已脱敏'
    Test-XqUpdateCase 'wrapped URL in native stderr' @{ExitCode=7; Stderr="proxy https://user:PRIVATE_VALUE`r`n  abc@example.invalid/ failed: 407"} `
        -Messages '运行状态未知','退出码 7','proxy','已脱敏','failed: 407'
    Test-XqUpdateCase 'nonzero exit without stderr' @{ExitCode=9; Stdout='{"detail":"PRIVATE_VALUE"}'} `
        -Messages '运行状态未知','退出码 9'
    Test-XqUpdateCase 'invalid JSON' @{Stdout='{broken'} -Failure '无法解析.*JSON'
} finally {
    Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
}
