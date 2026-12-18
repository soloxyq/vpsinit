#requires -Version 7.3
# ProxiFyre 单会话透明代理一键卸载与回退脚本
# 用法:
#   pwsh -File .\uninstall.ps1                                                # 卸载 ProxiFyre 与启动壳，默认保留 app-config.json / .bak / logs / routes.json 和 ProxiFyreUI 个人设置（%LOCALAPPDATA%\ProxiFyreUI）
#   pwsh -File .\uninstall.ps1 -PurgeConfig                                   # 卸载并清除上述配置文件、备份、日志和个人设置
#   pwsh -File .\uninstall.ps1 -RemoveDriver -RestoreProxifier                # 连同 WinpkFilter 驱动一并卸载，并恢复启动 ProxifierDrv

param(
    [switch]$RemoveDriver,
    [switch]$RestoreProxifier,
    [switch]$PurgeConfig
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Off

$pfDir = Join-Path $env:ProgramFiles "ProxiFyre"
$rmDrvFlag  = if ($RemoveDriver)     { 1 } else { 0 }
$resPxfFlag = if ($RestoreProxifier) { 1 } else { 0 }
$purgeFlag  = if ($PurgeConfig)      { 1 } else { 0 }
. (Join-Path $PSScriptRoot "setup-elevation.ps1")

$escPfDir   = $pfDir -replace "['\u2018\u2019\u201A\u201B]", '$&$&'

# 提权脚本直接经 UTF-16LE Base64 -EncodedCommand 传递，绝不把 .ps1 写入共享 %TEMP%，消除 UAC 等待期篡改风险。
$elevatedCore = @"
`$ErrorActionPreference = 'Stop'
Set-StrictMode -Off
`$DoRemoveDriver = $rmDrvFlag
`$DoRestoreProxifier = $resPxfFlag
`$DoPurgeConfig = $purgeFlag
`$PfDir = '$escPfDir'
# 按执行顺序登记本次请求的步骤，完成一项就移除一项，出错时列出尚未执行的操作。
`$steps = [ordered]@{
    Locks = '获取卸载锁'
    Processes = '结束托盘和启动壳'
    Service = '停止 ProxiFyreService'
    Product = '卸载 ProxiFyre'
}
if (`$DoPurgeConfig) { `$steps.Purge = '清除配置目录 (-PurgeConfig)' }
if (`$DoRemoveDriver) { `$steps.Driver = '卸载 Windows Packet Filter (NDISRD)' }
if (`$DoRestoreProxifier) { `$steps.Restore = '恢复启动 ProxifierDrv' }
`$steps.Local = '清理本地文件'

function Uninstall-MsiByName([string]`$Pattern) {
    `$paths = @(
        'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
        'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*'
    )
    `$items = Get-ItemProperty `$paths -ErrorAction SilentlyContinue | Where-Object { `$_.DisplayName -match `$Pattern }
    `$attempted = `$false
    foreach (`$it in `$items) {
        `$guid = `$it.PSChildName
        if (`$guid -match '^\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}$') {
            Write-Host "  正在卸载 `$(`$it.DisplayName) (`$(`$it.DisplayVersion)) `$guid ..."
            `$p = Start-Process -FilePath 'msiexec.exe' -ArgumentList "/x `$guid /qn /norestart" -Wait -PassThru
            if (`$p.ExitCode -notin @(0, 3010, 1605)) {
                throw "exit code `$(`$p.ExitCode) (`$guid)"
            }
            `$attempted = `$true
        }
    }
    return `$attempted
}

# 和 install-admin.ps1 顺序一致，在结束托盘和启动壳之前拿到两把锁，持有到提权阶段结束。
`$installLock = `$configLock = `$null
`$ownsInstallLock = `$ownsConfigLock = `$false
try {
    `$installBusy = '安装锁已被占用或无法打开，请稍后重新运行卸载。'
    try { `$installLock = [Threading.Mutex]::new(`$false, 'Global\XqWinTunInstall_v1') }
    catch [UnauthorizedAccessException], [Threading.WaitHandleCannotBeOpenedException] { throw `$installBusy }
    try { `$ownsInstallLock = `$installLock.WaitOne(0) } catch [Threading.AbandonedMutexException] { `$ownsInstallLock = `$true }
    if (-not `$ownsInstallLock) { throw `$installBusy }

    `$configBusy = '配置锁已被占用或无法打开，请稍后重新运行卸载。'
    try { `$configLock = [Threading.Mutex]::new(`$false, 'Global\XqWinTunConfig_v1') }
    catch [UnauthorizedAccessException], [Threading.WaitHandleCannotBeOpenedException] { throw `$configBusy }
    try { `$ownsConfigLock = `$configLock.WaitOne(0) } catch [Threading.AbandonedMutexException] { `$ownsConfigLock = `$true }
    if (-not `$ownsConfigLock) { throw `$configBusy }
    `$steps.Remove('Locks')

    `$procs = @(Get-Process -ErrorAction SilentlyContinue | Where-Object {
        `$_.ProcessName -eq 'xq-tun-tray' -or `$_.ProcessName -eq 'xq-tun-run' -or `$_.ProcessName -like 'xq-tun-run-*'
    })
    foreach (`$pr in `$procs) {
        try {
            Stop-Process -InputObject `$pr -Force -ErrorAction Stop
            `$exited = `$pr.WaitForExit(3000)
        } catch {
            if (`$pr.HasExited) { continue }
            throw "结束进程 `$(`$pr.ProcessName) (PID `$(`$pr.Id)) 失败: `$(`$_.Exception.Message)"
        }
        if (-not `$exited) { throw "等待进程 `$(`$pr.ProcessName) (PID `$(`$pr.Id)) 退出超时" }
    }
    `$steps.Remove('Processes')

    `$pfSvc = Get-Service -Name 'ProxiFyreService' -ErrorAction SilentlyContinue
    if (`$pfSvc -and `$pfSvc.Status -ne 'Stopped') {
        Stop-Service -Name 'ProxiFyreService' -Force -ErrorAction Stop
        `$pfSvc.Refresh()
        `$pfSvc.WaitForStatus('Stopped', [TimeSpan]::FromSeconds(15))
    }
    `$steps.Remove('Service')

    if (-not (Uninstall-MsiByName '^ProxiFyre$') -and
        (`$pfSvc -or (Test-Path -LiteralPath (Join-Path `$PfDir 'ProxiFyre.exe') -PathType Leaf))) {
        throw '未找到有效的 MSI 卸载项，但 ProxiFyreService 或 ProxiFyre.exe 仍存在'
    }
    `$steps.Remove('Product')

    if (`$DoPurgeConfig -eq 1) {
        if (Test-Path -LiteralPath `$PfDir) { Remove-Item -LiteralPath `$PfDir -Recurse -Force -ErrorAction Stop }
        `$steps.Remove('Purge')
    }

    if (`$DoRemoveDriver -eq 1) {
        if (-not (Uninstall-MsiByName 'Windows Packet Filter') -and
            (Get-Service -Name 'NDISRD' -ErrorAction SilentlyContinue)) {
            throw '未找到有效的 MSI 卸载项，但 NDISRD 服务仍存在'
        }
        `$steps.Remove('Driver')
    }

    if (`$DoRestoreProxifier -eq 1) {
        `$pxfSvc = Get-Service -Name 'ProxifierDrv' -ErrorAction SilentlyContinue
        if (`$pxfSvc -and `$pxfSvc.Status -ne 'Running') {
            Start-Service -Name 'ProxifierDrv' -ErrorAction Stop
        }
        `$steps.Remove('Restore')
    }
} catch {
    `$failed = `$steps[0]
    `$steps.RemoveAt(0)
    throw "`$failed 失败: `$(`$_.Exception.Message.TrimEnd('。'))。已跳过：`$(`$steps.Values -join '、')"
} finally {
    if (`$configLock) {
        if (`$ownsConfigLock) { try { `$configLock.ReleaseMutex() } catch { } }
        `$configLock.Dispose()
    }
    if (`$installLock) {
        if (`$ownsInstallLock) { try { `$installLock.ReleaseMutex() } catch { } }
        `$installLock.Dispose()
    }
}
"@

$allErrors = [System.Collections.Generic.List[string]]::new()
try { Invoke-XqSetupAdmin -Command $elevatedCore }
catch { $allErrors.Add("提权卸载阶段失败: $($_.Exception.Message)") }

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
