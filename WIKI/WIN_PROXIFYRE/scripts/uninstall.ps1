#requires -Version 7.3
# ProxiFyre 单会话透明代理一键卸载与回退脚本
# 用法:
#   pwsh -File .\uninstall.ps1                                                # 卸载 ProxiFyre 与启动壳，默认保留 app-config.json / .bak / logs
#   pwsh -File .\uninstall.ps1 -PurgeConfig                                   # 卸载并一并清除保留的配置文件、备份和日志
#   pwsh -File .\uninstall.ps1 -RemoveDriver -RestoreProxifier                # 连同 WinpkFilter 驱动一并卸载，并恢复启动 ProxifierDrv

param(
    [switch]$RemoveDriver,
    [switch]$RestoreProxifier,
    [switch]$PurgeConfig
)

$ErrorActionPreference = "Stop"

$pfDir = Join-Path $env:ProgramFiles "ProxiFyre"
$rmDrvFlag  = if ($RemoveDriver)     { 1 } else { 0 }
$resPxfFlag = if ($RestoreProxifier) { 1 } else { 0 }
$purgeFlag  = if ($PurgeConfig)      { 1 } else { 0 }
$errFile    = Join-Path ([System.IO.Path]::GetTempPath()) ("xq-wintun-uninstall-{0}.err" -f [guid]::NewGuid().ToString('N'))

$escPfDir   = $pfDir -replace "['\u2018\u2019\u201A\u201B]", '$&$&'
$escErrFile = $errFile -replace "['\u2018\u2019\u201A\u201B]", '$&$&'

# 提权脚本直接经 UTF-16LE Base64 -EncodedCommand 传递，绝不把 .ps1 写入共享 %TEMP%，消除 UAC 等待期篡改风险。
$elevatedCore = @"
`$ErrorActionPreference = 'Stop'
`$DoRemoveDriver = $rmDrvFlag
`$DoRestoreProxifier = $resPxfFlag
`$DoPurgeConfig = $purgeFlag
`$PfDir = '$escPfDir'
`$errs = [System.Collections.Generic.List[string]]::new()

function Uninstall-MsiByName([string]`$Pattern) {
    `$paths = @(
        'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
        'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
    )
    `$items = Get-ItemProperty `$paths -ErrorAction SilentlyContinue | Where-Object { `$_.DisplayName -match `$Pattern }
    foreach (`$it in `$items) {
        `$guid = `$it.PSChildName
        if (`$guid -match '^\{[0-9A-Fa-f\-]+\}$') {
            Write-Host "  正在卸载 `$(`$it.DisplayName) (`$(`$it.DisplayVersion)) `$guid ..."
            `$p = Start-Process -FilePath 'msiexec.exe' -ArgumentList "/x `$guid /qn /norestart" -Wait -PassThru
            if (`$p.ExitCode -notin @(0, 3010, 1605)) {
                `$errs.Add("卸载 `$(`$it.DisplayName) 失败: exit code `$(`$p.ExitCode)")
            }
        }
    }
}

try {
    `$procs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
        `$_.ProcessName -eq 'xq-tun-tray' -or `$_.ProcessName -eq 'xq-tun-run' -or `$_.ProcessName -like 'xq-tun-run-*'
    })
    foreach (`$pr in `$procs) {
        try {
            Stop-Process -InputObject `$pr -Force -ErrorAction Stop
            if (-not `$pr.WaitForExit(3000)) {
                `$errs.Add("等待进程 `$(`$pr.ProcessName) (PID `$(`$pr.Id)) 退出超时")
            }
        } catch {
            if (-not `$pr.HasExited) { `$errs.Add("结束进程 `$(`$pr.ProcessName) (PID `$(`$pr.Id)) 失败: `$(`$_.Exception.Message)") }
        }
    }

    `$pfSvc = Get-Service -Name 'ProxiFyreService' -ErrorAction SilentlyContinue
    if (`$pfSvc -and `$pfSvc.Status -ne 'Stopped') {
        try {
            Stop-Service -Name 'ProxiFyreService' -Force -ErrorAction Stop
            `$pfSvc.Refresh()
            `$pfSvc.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(15))
        } catch {
            `$errs.Add("停止 ProxiFyreService 失败: `$(`$_.Exception.Message)")
        }
    }

    Uninstall-MsiByName '^ProxiFyre$'

    if (`$DoPurgeConfig -eq 1 -and (Test-Path -LiteralPath `$PfDir)) {
        try { Remove-Item -LiteralPath `$PfDir -Recurse -Force -ErrorAction Stop }
        catch { `$errs.Add("删除配置目录 `$PfDir 失败: `$(`$_.Exception.Message)") }
    }

    if (`$DoRemoveDriver -eq 1) {
        Uninstall-MsiByName 'Windows Packet Filter'
    }

    if (`$DoRestoreProxifier -eq 1) {
        `$pxfSvc = Get-Service -Name 'ProxifierDrv' -ErrorAction SilentlyContinue
        if (`$pxfSvc -and `$pxfSvc.Status -ne 'Running') {
            try { Start-Service -Name 'ProxifierDrv' -ErrorAction Stop }
            catch { `$errs.Add("恢复启动 ProxifierDrv 失败: `$(`$_.Exception.Message)") }
        }
    }
} catch {
    `$errs.Add(`$_.Exception.Message)
}

if (`$errs.Count -gt 0) {
    throw (`$errs -join '; ')
}
"@

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$allErrors = [System.Collections.Generic.List[string]]::new()
try {
    if ($isAdmin) {
        try {
            & ([scriptblock]::Create($elevatedCore))
        } catch {
            $allErrors.Add("提权卸载阶段失败: $($_.Exception.Message)")
        }
    } else {
        Write-Host "即将请求管理员权限 (UAC) 执行卸载与清理，请在弹窗点击'是' ..." -ForegroundColor Yellow
        $elevatedWrapped = @"
try {
$elevatedCore
    exit 0
} catch {
    try { [System.IO.File]::WriteAllText('$escErrFile', `$_.Exception.Message, [System.Text.UTF8Encoding]::new(`$false)) } catch { }
    exit 1
}
"@
        $encoded = [Convert]::ToBase64String([System.Text.Encoding]::Unicode.GetBytes($elevatedWrapped))
        $argList = @(
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy", "Bypass",
            "-EncodedCommand", $encoded
        )
        $proc = Start-Process -FilePath "$PSHOME\pwsh.exe" -Verb RunAs -Wait -PassThru -ArgumentList $argList
        if ($proc.ExitCode -ne 0) {
            $rawErr = if (Test-Path -LiteralPath $errFile) { [System.IO.File]::ReadAllText($errFile, [System.Text.UTF8Encoding]::new($false)).Trim() } else { "" }
            $detail = if (-not [string]::IsNullOrWhiteSpace($rawErr)) { $rawErr } else { "exit code $($proc.ExitCode)" }
            $allErrors.Add("提权卸载阶段失败: $detail")
        }
    }
} finally {
    Remove-Item -LiteralPath $errFile -Force -ErrorAction SilentlyContinue
}

# 若提权阶段已失败（例如用户取消 UAC 或 MSI 卸载报错），不再擅自删除本地产物并明确报错退出。
if ($allErrors.Count -gt 0) {
    Write-Host ("[X] 卸载失败: {0}" -f ($allErrors -join "; ")) -ForegroundColor Red
    throw ($allErrors -join "; ")
}

$launcherDir = Join-Path $env:LOCALAPPDATA "xq-wintun"
if (Test-Path -LiteralPath $launcherDir) {
    if ($PurgeConfig) {
        try { Remove-Item -LiteralPath $launcherDir -Recurse -Force -ErrorAction Stop }
        catch { $allErrors.Add("删除 $launcherDir 失败: $($_.Exception.Message)") }
    } else {
        # 默认保留用户路由别名配置 routes.json，仅清理编译产物、脚本与槽位启动壳副本
        $routesJson = Join-Path $launcherDir "routes.json"
        $hasRoutesJson = Test-Path -LiteralPath $routesJson -PathType Leaf
        $children = @(Get-ChildItem -LiteralPath $launcherDir -Force -ErrorAction Stop | Where-Object {
            -not ($hasRoutesJson -and $_.FullName -ieq $routesJson)
        })
        $childFailed = $false
        foreach ($child in $children) {
            try { Remove-Item -LiteralPath $child.FullName -Recurse -Force -ErrorAction Stop }
            catch {
                $childFailed = $true
                $allErrors.Add("删除 $($child.FullName) 失败: $($_.Exception.Message)")
            }
        }
        if (-not $hasRoutesJson -and -not $childFailed) {
            try { Remove-Item -LiteralPath $launcherDir -Recurse -Force -ErrorAction Stop }
            catch { $allErrors.Add("删除 $launcherDir 失败: $($_.Exception.Message)") }
        }
    }
}
if ($PurgeConfig) {
    $guiPref = Join-Path $env:LOCALAPPDATA "ProxiFyreUI"
    if (Test-Path -LiteralPath $guiPref) {
        try { Remove-Item -LiteralPath $guiPref -Recurse -Force -ErrorAction Stop }
        catch { $allErrors.Add("删除 $guiPref 失败: $($_.Exception.Message)") }
    }
}

if ($allErrors.Count -gt 0) {
    Write-Host ("[X] 卸载未完全成功，以下项清理失败: {0}" -f ($allErrors -join "; ")) -ForegroundColor Red
    throw ($allErrors -join "; ")
}

Write-Host "[OK] 卸载已完成。" -ForegroundColor Green
Write-Host ("  ProxiFyreService 存在: {0}" -f [bool](Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue))
Write-Host ("  NDISRD 驱动服务 存在 : {0}" -f [bool](Get-Service -Name "NDISRD" -ErrorAction SilentlyContinue))
if (-not $PurgeConfig -and (Test-Path -LiteralPath $pfDir)) {
    Write-Host "  已保留 $pfDir 下的配置文件、备份与日志 (如需一并删除请加 -PurgeConfig)。" -ForegroundColor Gray
}
if (Get-Service -Name "ProxifierDrv" -ErrorAction SilentlyContinue) {
    Write-Host ("  ProxifierDrv 状态    : {0}" -f (Get-Service -Name "ProxifierDrv").Status)
}
