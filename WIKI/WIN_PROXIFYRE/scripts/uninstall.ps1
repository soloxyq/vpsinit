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

$uninstallHelper = Join-Path ([System.IO.Path]::GetTempPath()) "xq-wintun-elevated-uninstall.ps1"
$helperTemplate = @'
param(
    [int]$DoRemoveDriver,
    [int]$DoRestoreProxifier,
    [int]$DoPurgeConfig
)
$ErrorActionPreference = "Stop"

function Uninstall-MsiByName([string]$Pattern) {
    $paths = @(
        "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*"
    )
    $items = Get-ItemProperty $paths -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -match $Pattern }
    foreach ($it in $items) {
        $guid = $it.PSChildName
        if ($guid -match '^\{[0-9A-Fa-f\-]+\}$') {
            Write-Host "  正在卸载 $($it.DisplayName) ($($it.DisplayVersion)) $guid ..."
            $p = Start-Process -FilePath "msiexec.exe" -ArgumentList "/x $guid /qn /norestart" -Wait -PassThru
            if ($p.ExitCode -notin @(0, 3010, 1605)) {
                throw "卸载 $($it.DisplayName) 失败: $($p.ExitCode)"
            }
        }
    }
}

Get-Process -ErrorAction SilentlyContinue | Where-Object { $_.ProcessName -eq 'xq-tun-tray' -or $_.ProcessName -eq 'xq-tun-run' -or $_.ProcessName -like 'xq-tun-run-*' } | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 300

if (Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue) {
    Stop-Service -Name "ProxiFyreService" -Force -ErrorAction SilentlyContinue
}

Uninstall-MsiByName '^ProxiFyre$'

if ($DoPurgeConfig -eq 1 -and (Test-Path -LiteralPath "C:\Program Files\ProxiFyre")) {
    Remove-Item -LiteralPath "C:\Program Files\ProxiFyre" -Recurse -Force -ErrorAction SilentlyContinue
}

if ($DoRemoveDriver -eq 1) {
    Uninstall-MsiByName 'Windows Packet Filter'
}

if ($DoRestoreProxifier -eq 1) {
    if (Get-Service -Name "ProxifierDrv" -ErrorAction SilentlyContinue) {
        Start-Service -Name "ProxifierDrv" -ErrorAction SilentlyContinue
    }
}
'@

[System.IO.File]::WriteAllText($uninstallHelper, $helperTemplate, [System.Text.UTF8Encoding]::new($true))

$rmDrvFlag  = if ($RemoveDriver)     { 1 } else { 0 }
$resPxfFlag = if ($RestoreProxifier) { 1 } else { 0 }
$purgeFlag  = if ($PurgeConfig)      { 1 } else { 0 }

$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
try {
    if ($isAdmin) {
        & $uninstallHelper -DoRemoveDriver $rmDrvFlag -DoRestoreProxifier $resPxfFlag -DoPurgeConfig $purgeFlag
    } else {
        Write-Host "即将请求管理员权限 (UAC) 执行卸载与清理，请在弹窗点击'是' ..." -ForegroundColor Yellow
        $argList = @(
            "-NoProfile",
            "-ExecutionPolicy", "Bypass",
            "-File", "`"$uninstallHelper`"",
            "-DoRemoveDriver", "$rmDrvFlag",
            "-DoRestoreProxifier", "$resPxfFlag",
            "-DoPurgeConfig", "$purgeFlag"
        )
        $proc = Start-Process -FilePath "powershell.exe" -Verb RunAs -Wait -PassThru -ArgumentList $argList
        if ($proc.ExitCode -ne 0) {
            throw "提权卸载失败 (exit code $($proc.ExitCode))"
        }
    }
} finally {
    Remove-Item -LiteralPath $uninstallHelper -Force -ErrorAction SilentlyContinue
}

$launcherDir = Join-Path $env:LOCALAPPDATA "xq-wintun"
if (Test-Path -LiteralPath $launcherDir) {
    if ($PurgeConfig) {
        Remove-Item -LiteralPath $launcherDir -Recurse -Force -ErrorAction SilentlyContinue
    } else {
        # 默认保留用户路由别名配置 routes.json，仅清理编译产物、脚本与槽位启动壳副本
        $routesJson = Join-Path $launcherDir "routes.json"
        $hasRoutesJson = Test-Path -LiteralPath $routesJson -PathType Leaf
        Get-ChildItem -LiteralPath $launcherDir -Force -ErrorAction SilentlyContinue | Where-Object {
            -not ($hasRoutesJson -and $_.FullName -ieq $routesJson)
        } | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        if (-not $hasRoutesJson) {
            Remove-Item -LiteralPath $launcherDir -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}
if ($PurgeConfig) {
    $guiPref = Join-Path $env:LOCALAPPDATA "ProxiFyreUI"
    if (Test-Path -LiteralPath $guiPref) {
        Remove-Item -LiteralPath $guiPref -Recurse -Force -ErrorAction SilentlyContinue
    }
}

Write-Host "[OK] 卸载已完成。" -ForegroundColor Green
Write-Host ("  ProxiFyreService 存在: {0}" -f [bool](Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue))
Write-Host ("  NDISRD 驱动服务 存在 : {0}" -f [bool](Get-Service -Name "NDISRD" -ErrorAction SilentlyContinue))
if (-not $PurgeConfig -and (Test-Path -LiteralPath "C:\Program Files\ProxiFyre")) {
    Write-Host "  已保留 C:\Program Files\ProxiFyre 下的配置文件、备份与日志 (如需一并删除请加 -PurgeConfig)。" -ForegroundColor Gray
}
if (Get-Service -Name "ProxifierDrv" -ErrorAction SilentlyContinue) {
    Write-Host ("  ProxifierDrv 状态    : {0}" -f (Get-Service -Name "ProxifierDrv").Status)
}
