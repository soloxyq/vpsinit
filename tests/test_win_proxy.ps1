# Run with powershell.exe and pwsh.exe -NoProfile -NonInteractive -File tests/test_win_proxy.ps1
using namespace System.Management.Automation.Language
$ErrorActionPreference = 'Stop'
$scripts = Join-Path (Split-Path -Parent $PSScriptRoot) 'WIKI\WIN_PROXY\scripts'
# An old profile definition after the dot-source would override the shared updater.
foreach ($file in 'profile.ps5.ps1','profile.ps7.ps1','xq_common.ps1') {
    $tokens = $errors = $null
    $tree = [Parser]::ParseFile((Join-Path $scripts $file), [ref]$tokens, [ref]$errors)
    if ($errors) { throw ($errors -join [Environment]::NewLine) }
    $definitions = $tree.FindAll({param($node) $node -is [FunctionDefinitionAst] -and $node.Name -eq 'xq_codex_update'}, $true)
    if ($file -eq 'xq_common.ps1') {
        if ($definitions.Count -ne 1) { throw 'Expected one shared xq_codex_update' }
        $update = $definitions[0]
    } elseif ($definitions.Count) {
        throw "$file overrides xq_codex_update"
    }
}

# Exclude the nested installer and the two TCP probe statements. Leave all decisions,
# native command handling and version checks in the production function.
$external = $update.Body.EndBlock.Statements | Where-Object {
    ($_ -is [FunctionDefinitionAst] -and $_.Name -eq 'Install-XqCodexDaemon') -or
    ($_ -is [AssignmentStatementAst] -and $_.Left.Extent.Text -eq '$tcp') -or
    ($_ -is [TryStatementAst] -and $_.Extent.Text -match '\$tcp\.ConnectAsync')
}
if ($external.Count -ne 3) { throw 'Cannot isolate the installer and TCP probe' }
$offline = $update.Extent.Text
foreach ($statement in $external) { $offline = $offline.Replace($statement.Extent.Text, '') }
if ($offline -match 'ConnectAsync|Invoke-WebRequest|Get-AuthenticodeSignature') { throw 'Unexpected live dependency' }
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
        'view' { return '0.178.0' }
        'install' {
            if ($args -notcontains '@openai/codex@0.178.0') { throw "Wrong npm target $args" }
            $fixture.Events += 'cli'
            if ($fixture.NpmFails) { $global:LASTEXITCODE = 1; return }
            [IO.File]::WriteAllText($cliFile, 'codex-cli 0.178.0')
        }
        default { throw "Unexpected npm command $args" }
    }
}

function Install-XqCodexDaemon {
    $fixture.Events += 'daemon'
    [IO.File]::WriteAllText($daemonFile, 'codex-cli 0.177.4')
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

function Read-Host {
    $fixture.Events += 'prompt'
    return $fixture.Answer
}

function Test-XqUpdateCase {
    param([string]$Label, [hashtable]$Settings, [switch]$UpdateNow,
          [string]$Events='OpenAI', [string]$Calls='version', [string[]]$Messages, [string]$Failure)

    $fixture = @{
        Cli='0.178.0'; Daemon='0.177.4'; Running='0.177.4'; After='0.177.4'
        Events=@(); Answer='n'; Status='running'; ExitCode=0; AfterExit=0; Stderr=''
    }
    foreach ($key in $Settings.Keys) { $fixture[$key] = $Settings[$key] }
    [IO.File]::WriteAllText($cliFile, "codex-cli $($fixture.Cli)")
    [IO.File]::WriteAllText($daemonFile, "codex-cli $($fixture.Daemon)")
    [IO.File]::WriteAllText($stderrFile, $fixture.Stderr)
    [IO.File]::WriteAllText($callsFile, '')
    $state = @{status=$fixture.Status; appServerVersion=$fixture.Running} | ConvertTo-Json -Compress
    if ($fixture.InvalidJson) { $state = '{broken' }
    [IO.File]::WriteAllText($stateFile, $state)

    # Use a native process for both --version and the daemon protocol. Keep stdout
    # and stderr separate so a warning exercises Windows PowerShell 5.1 redirection.
    $shim = @"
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
    [IO.File]::WriteAllText($cliCmd, $shim, [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText($daemonCmd, $shim, [Text.Encoding]::ASCII)

    $output = @()
    $caught = ''
    try {
        xq_codex_update -proxyHost '127.0.0.1' -proxyPort 1 -Check:(!$UpdateNow) 3>&1 6>&1 |
            ForEach-Object { $output += [string]$_ }
    } catch {
        $caught = $_.Exception.Message
    }
    $log = $output -join [Environment]::NewLine
    if ("$log $caught" -match 'PRIVATE_VALUE') { throw "$Label exposed a credential" }
    if ($fixture.ExitCode -and $log -match '正常运行|未运行') { throw "$Label reported a known state. $log" }
    $actual = [IO.File]::ReadAllLines($callsFile) -join ','
    if (($Failure -and $caught -notmatch $Failure) -or (!$Failure -and $caught)) {
        throw "$Label expected failure [$Failure], got [$caught]. $log"
    }
    if (($fixture.Events -join ',') -ne $Events -or $actual -ne $Calls) {
        throw "$Label expected $Events / $Calls, got $($fixture.Events) / $actual. $log"
    }
    foreach ($message in $Messages) {
        if ($log -notmatch $message) { throw "$Label missing $message. $log" }
    }
    Write-Output "PASS $Label"
}

$null = [IO.Directory]::CreateDirectory($temp)
try {
    foreach ($mode in 'error','missing','invalid') {
        Test-XqUpdateCase "fallback on $mode" @{Primary=$mode} -Events 'OpenAI,GitHub' -Messages '正常运行'
    }
    Test-XqUpdateCase 'both sources failed' @{Primary='missing'; BackupFails=$true; Cli='0.175.0'} `
        -UpdateNow -Events 'OpenAI,GitHub' -Calls '' -Failure 'OpenAI.*GitHub'
    Test-XqUpdateCase 'check only' @{Cli='0.175.0'; Daemon='0.177.3'; Running='0.177.2'} `
        -Messages 'CLI.*可更新','daemon.*可更新','待重启'
    Test-XqUpdateCase 'no downgrade' @{Cli='0.179.0-alpha.1'; Daemon='0.178.0'; Running='0.178.0'} `
        -UpdateNow -Messages '本地较新','正常运行'
    Test-XqUpdateCase 'CLI only, daemon stopped' @{Cli='0.175.0'; Status='stopped'} `
        -UpdateNow -Events 'OpenAI,cli' -Messages 'CLI\s+0\.178\.0\s+\[已是最新\]','未运行'
    Test-XqUpdateCase 'npm failure stops daemon install' @{Cli='0.175.0'; Daemon='0.177.3'; NpmFails=$true} `
        -UpdateNow -Events 'OpenAI,cli' -Calls '' -Failure 'npm 更新失败'
    Test-XqUpdateCase 'daemon only, defer restart' @{Daemon='0.177.3'; Running='0.177.3'} `
        -UpdateNow -Events 'OpenAI,daemon,prompt' -Messages '待重启','暂未重启'
    Test-XqUpdateCase 'confirm restart' @{Running='0.177.3'; Answer='yes'} `
        -UpdateNow -Events 'OpenAI,prompt' -Calls 'version,restart,version' -Messages '正常运行'
    Test-XqUpdateCase 'restart version mismatch' @{Running='0.177.3'; Answer='y'; After='0.177.3'} `
        -UpdateNow -Events 'OpenAI,prompt' -Calls 'version,restart,version' -Failure '重启后版本不符'
    Test-XqUpdateCase 'post-restart query failed' @{Running='0.177.3'; Answer='y'; AfterExit=8; Stderr='socket error'} `
        -UpdateNow -Events 'OpenAI,prompt' -Calls 'version,restart,version' -Failure '重启后状态查询失败.*退出码 8.*socket error'
    Test-XqUpdateCase 'stderr warning before JSON' @{Stderr='warning'} -Messages '正常运行'
    Test-XqUpdateCase 'unknown state, redacted stderr' @{ExitCode=7; Stderr="socket error: Bearer`r`nPRIVATE_VALUE"} `
        -Messages '运行状态未知','退出码 7','socket error','已脱敏'
    Test-XqUpdateCase 'invalid JSON' @{InvalidJson=$true} -Failure '无法解析.*JSON'
} finally {
    foreach ($file in $cliCmd,$daemonCmd,$cliFile,$daemonFile,$stateFile,$exitFile,$stderrFile,$callsFile) {
        [IO.File]::Delete($file)
    }
    [IO.Directory]::Delete($temp, $false)
}
