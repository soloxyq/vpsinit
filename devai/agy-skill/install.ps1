#requires -Version 7.2
<#
.SYNOPSIS
安装或更新 Claude Code 的 agy skill，并检查 agy 是否可用。

.DESCRIPTION
把本目录下的 agy 文件夹装到 -Destination（默认 ~\.claude\skills\agy）。装好后两边逐个文件一致，
目标里多出的文件（例如开发时用的 evals）不保留；已是最新时什么都不改。

目标已有其他内容时，旧版整个移到 skills 的同级目录 skill-backups（默认 ~\.claude\skill-backups\agy-<时间>）。
备份不放在 skills 目录下，免得 Claude Code 把它当成第二个 agy skill 加载。新版先复制到 skill-backups 里核对，
无误才换上去；中途出错或被 Ctrl+C 打断时，旧版放回原处，放不回时会说出它在哪。

然后检查能否找到 agy、是否已登录、账号能否用默认模型，缺什么只提示，不中断。
带 -Test 时，再对装好的 Invoke-Agy.ps1 跑 tests\run-fake-tests.ps1：用假 agy 运行，不耗 Gemini 配额。

.PARAMETER Destination
skill 的安装目录，默认 ~\.claude\skills\agy。

.PARAMETER Test
安装后跑回归测试；有测试不通过时退出码为 1。

.EXAMPLE
pwsh -NoProfile -File .\devai\agy-skill\install.ps1 -Test
#>
param(
    [string]$Destination = (Join-Path $HOME '.claude\skills\agy'),
    [switch]$Test
)
$ErrorActionPreference = 'Stop'

# 相对路径 -> SHA-256，只含文件。
function Get-SkillTree([string]$Root) {
    $tree = @{}
    if (Test-Path -LiteralPath $Root -PathType Container) {
        $full = (Resolve-Path -LiteralPath $Root).ProviderPath.TrimEnd('\')
        foreach ($file in Get-ChildItem -LiteralPath $full -Recurse -File -Force) {
            $tree[$file.FullName.Substring($full.Length + 1)] = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash
        }
    }
    $tree
}

function Test-SameTree([hashtable]$Expected, [hashtable]$Actual) {
    if ($Expected.Count -ne $Actual.Count) { return $false }
    foreach ($key in $Expected.Keys) { if ($Actual[$key] -ne $Expected[$key]) { return $false } }
    return $true
}

# 查找顺序与 Invoke-Agy.ps1 相同。
function Find-Agy {
    if ($env:AGY_EXE -and (Test-Path -LiteralPath $env:AGY_EXE -PathType Leaf)) { return $env:AGY_EXE }
    $command = Get-Command agy -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($command) { return $command.Source }
    $default = Join-Path $env:LOCALAPPDATA 'agy\bin\agy.exe'
    if (Test-Path -LiteralPath $default -PathType Leaf) { return $default }
}

# 运行一条 agy 命令并收下全部输出，不显示在屏幕上（login --status 的输出含账号）。
# 返回 Exit（启动不了或超时为 $null）、Output 和给提示用的 Problem（退出码、超时或启动不了的原因）。
# 标准输入立即关闭，命令不会停下来等输入。
function Invoke-AgyQuiet([string]$Exe, [string[]]$Arguments, [int]$TimeoutMs = 30000) {
    $psi = [Diagnostics.ProcessStartInfo]::new($Exe)
    foreach ($argument in $Arguments) { $psi.ArgumentList.Add($argument) }
    $psi.RedirectStandardInput = $psi.RedirectStandardOutput = $psi.RedirectStandardError = $true
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.StandardOutputEncoding = $psi.StandardErrorEncoding = [Text.UTF8Encoding]::new($false)
    try { $process = [Diagnostics.Process]::Start($psi) }
    catch { return [pscustomobject]@{ Exit = $null; Output = ''; Problem = "无法启动：$($_.Exception.GetBaseException().Message)" } }
    try {
        $process.StandardInput.Close()
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $null = $process.StandardError.ReadToEndAsync()   # 只为读空，免得 agy 写满管道后卡住
        if (-not $process.WaitForExit($TimeoutMs)) {
            $process.Kill($true)
            return [pscustomobject]@{ Exit = $null; Output = ''; Problem = "$($TimeoutMs / 1000) 秒内没有返回" }
        }
        $process.WaitForExit()
        [pscustomobject]@{ Exit = $process.ExitCode; Output = $stdout.Result.Trim(); Problem = "退出码 $($process.ExitCode)" }
    } finally {
        $process.Dispose()
    }
}

$source = Join-Path $PSScriptRoot 'agy'
if (-not (Test-Path -LiteralPath (Join-Path $source 'SKILL.md') -PathType Leaf)) {
    throw "找不到 $source\SKILL.md。请运行仓库 devai\agy-skill 目录里的 install.ps1。"
}
# 相对路径按 PowerShell 的当前位置解释，不按进程的工作目录。
$Destination = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Destination).TrimEnd('\')
$skillsDir = Split-Path $Destination -Parent
$backupParent = Split-Path $skillsDir -Parent
if (-not $backupParent) { $backupParent = $skillsDir }
$backupRoot = Join-Path $backupParent 'skill-backups'

Write-Host "=== 1. 安装 skill ===" -ForegroundColor Cyan
$wanted = Get-SkillTree $source
$existing = Get-Item -LiteralPath $Destination -Force -ErrorAction SilentlyContinue
if ($existing -and $existing.LinkType) {
    throw "$Destination 是链接（$($existing.LinkType)，指向 $($existing.Target)）。本脚本不改链接：请直接更新它指向的目录，或删掉链接后重跑。"
}
if ($existing -and -not $existing.PSIsContainer) { throw "$Destination 是文件，不是目录。" }
if ($existing -and (Test-SameTree $wanted (Get-SkillTree $Destination))) {
    Write-Host "  [PASS] 已是最新: $Destination ($($wanted.Count) 个文件)"
} else {
    $null = New-Item -ItemType Directory -Force -Path $backupRoot, $skillsDir
    $staging = Join-Path $backupRoot ('.staging-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    $backup = $null
    $swapped = $false
    try {
        Copy-Item -LiteralPath $source -Destination $staging -Recurse
        if (-not (Test-SameTree $wanted (Get-SkillTree $staging))) { throw "复制出的文件与 $source 不一致。" }
        if ($existing) {
            $stem = Join-Path $backupRoot ('{0}-{1:yyyyMMdd-HHmmss}' -f (Split-Path $Destination -Leaf), (Get-Date))
            $backup = $stem
            $n = 2
            while (Test-Path -LiteralPath $backup) { $backup = "$stem-$n"; $n++ }
            Move-Item -LiteralPath $Destination -Destination $backup
        }
        Move-Item -LiteralPath $staging -Destination $Destination
        $swapped = $true
    } finally {
        # 新版没换上去（出错，或按了 Ctrl+C：那时 catch 不会执行，finally 会）就把旧版放回原处，放不回就说出它在哪。
        if (-not $swapped -and $backup -and (Test-Path -LiteralPath $backup)) {
            $restored = $false
            if (-not (Test-Path -LiteralPath $Destination)) {
                try { Move-Item -LiteralPath $backup -Destination $Destination; $restored = $true } catch { }
            }
            if (-not $restored) { Write-Host "  [FAIL] 原有版本没能放回 $Destination，现在在: $backup" -ForegroundColor Red }
        }
        if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue }
        # 首次安装没有旧版要备份，不留下空的备份目录。
        if (-not (Get-ChildItem -LiteralPath $backupRoot -Force -ErrorAction SilentlyContinue)) { Remove-Item -LiteralPath $backupRoot -ErrorAction SilentlyContinue }
    }
    if ($backup) { Write-Host "  [INFO] 原有版本已移到: $backup" }
    Write-Host "  [PASS] 已安装: $Destination ($($wanted.Count) 个文件)"
}

Write-Host "=== 2. 检查 agy ===" -ForegroundColor Cyan
$agy = Find-Agy
if (-not $agy) {
    Write-Host "  [WARN] 没有找到 agy。请安装 Google Antigravity CLI（默认装在 %LOCALAPPDATA%\agy\bin），再执行 agy login。装在别处时，用环境变量 AGY_EXE 指定 agy.exe 的完整路径。" -ForegroundColor Yellow
} else {
    $version = Invoke-AgyQuiet $agy '--version'
    if ($version.Exit -ne 0) {
        Write-Host "  [WARN] $agy 无法运行（agy --version：$($version.Problem)）。" -ForegroundColor Yellow
    } else {
        Write-Host "  [PASS] agy $(($version.Output -split "`r?`n")[0]): $agy"
        $login = Invoke-AgyQuiet $agy 'login', '--status'
        if ($login.Exit -eq 0) {
            Write-Host "  [PASS] 已登录"
            # 与 Invoke-Agy.ps1 的默认 -Model 相同。
            $models = Invoke-AgyQuiet $agy 'models'
            $ids = @(if ($models.Exit -eq 0) { $models.Output -split "`r?`n" | ForEach-Object { ($_ -split "`t")[0].Trim() } | Where-Object { $_ } })
            if ('gemini-4-neon-xhigh' -in $ids) {
                Write-Host "  [PASS] 账号可用默认模型 gemini-4-neon-xhigh"
            } elseif ($ids) {
                Write-Host "  [WARN] 账号的模型列表里没有 gemini-4-neon-xhigh，调用时请用 -Model 指定其他模型（agy models 查看）。" -ForegroundColor Yellow
            } else {
                Write-Host "  [WARN] 没能读出模型列表（agy models：$($models.Problem)），请手动执行确认。" -ForegroundColor Yellow
            }
        } elseif ($null -eq $login.Exit) {
            Write-Host "  [WARN] 没能确认是否已登录（agy login --status：$($login.Problem)），请手动执行确认。" -ForegroundColor Yellow
        } else {
            Write-Host "  [WARN] 尚未登录（agy login --status 退出码 $($login.Exit)）：请执行 agy login。" -ForegroundColor Yellow
        }
    }
}

if ($Test) {
    Write-Host "=== 3. 回归测试（假 agy，不耗配额）===" -ForegroundColor Cyan
    $runner = Join-Path $PSScriptRoot 'tests\run-fake-tests.ps1'
    & (Join-Path $PSHOME 'pwsh.exe') -NoProfile -NonInteractive -File $runner -Script (Join-Path $Destination 'scripts\Invoke-Agy.ps1')
    if ($LASTEXITCODE) {
        Write-Host "[FAIL] 回归测试没有全部通过（退出码 $LASTEXITCODE）。" -ForegroundColor Red
        exit 1
    }
}
Write-Host "[OK] 完成。新开的 Claude Code 会话即可使用 agy skill。" -ForegroundColor Green
