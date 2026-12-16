#requires -Version 7.3
# install.ps1 提权后执行。所有路径及上游参数来自调用者的预检结果。
param(
    [Parameter(Mandatory)][string]$WinpkPath,
    [Parameter(Mandatory)][string]$PfPath,
    [Parameter(Mandatory)][string]$LauncherPath,
    [Parameter(Mandatory)][string]$Endpoint,
    [Parameter(Mandatory)][string]$OriginalHash,
    [int]$ResetConfig,
    [int]$StopProxifier,
    [int]$StartService,
    [string]$ErrorFile
)
$ErrorActionPreference = 'Stop'
try {
    $installDir = Join-Path $env:ProgramFiles 'ProxiFyre'
    $destCfg = Join-Path $installDir 'app-config.json'
    $currentHash = if (Test-Path -LiteralPath $destCfg) { (Get-FileHash -LiteralPath $destCfg).Hash } else { 'Missing' }
    if ($currentHash -ne $OriginalHash) { throw '预检后 app-config.json 已改变，请重新运行安装。' }
    $firstInstall = $OriginalHash -eq 'Missing'
    $wasRunning = (Get-Service -Name 'ProxiFyreService' -ErrorAction SilentlyContinue).Status -eq 'Running'

    if ($StopProxifier) {
        Get-Process -Name "Proxifier" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
        if (Get-Service -Name "ProxifierDrv" -ErrorAction SilentlyContinue) {
            Stop-Service -Name "ProxifierDrv" -Force -ErrorAction SilentlyContinue
        }
    }

    $ndis = Get-Service -Name "NDISRD" -ErrorAction SilentlyContinue
    $drvFile = Join-Path $env:WINDIR "System32\drivers\ndisrd.sys"
    $needWinpk = (-not $ndis) -or (-not (Test-Path -LiteralPath $drvFile)) -or ([Version]((Get-Item -LiteralPath $drvFile).VersionInfo.FileVersion -split ' ')[0] -lt [Version]"3.6.1.0")
    if ($needWinpk) {
        $msiArgs1 = "/i `"$WinpkPath`" /qn /norestart"
        $p1 = Start-Process -FilePath "msiexec.exe" -ArgumentList $msiArgs1 -Wait -PassThru
        if ($p1.ExitCode -notin @(0, 3010)) { throw "WinpkFilter MSI 安装失败: $($p1.ExitCode)" }
    }

    $pfExe = Join-Path $installDir 'ProxiFyre.exe'
    $needPf = (-not (Test-Path -LiteralPath $pfExe)) -or ([Version]((Get-Item -LiteralPath $pfExe).VersionInfo.FileVersion -split ' ')[0] -lt [Version]"2.10.0")
    $restoredConfig = $false
    if ($needPf) {
        # 卸载后可能仍留有用户配置。MSI 写入示例文件、安装失败或被 Ctrl+C 中断时都要保留原始内容。
        if (-not $firstInstall) { $original = [IO.File]::ReadAllBytes($destCfg) }
        $msiError = $null
        $msiCompleted = $false
        try {
            $msiArgs2 = "/i `"$PfPath`" /qn /norestart"
            # Ctrl+C 会打断 Start-Process -Wait，MSI 却继续运行；WaitForExit() 不会被打断，MSI 退出后才轮到 finally 写回。
            $p2 = Start-Process -FilePath "msiexec.exe" -ArgumentList $msiArgs2 -PassThru
            $p2.WaitForExit()
            if ($p2.ExitCode -notin @(0, 3010)) { throw "ProxiFyre MSI 安装失败: $($p2.ExitCode)" }
            $msiCompleted = $true
        } catch {
            $msiError = $_.Exception.Message
        } finally {
            # 写回放在 finally：Ctrl+C 打断命令时会跳过 catch 及其后的语句，只执行 finally。落在 WaitForExit() 期间的 Ctrl+C
            # 要等到之后的第一个命令（cmdlet 或函数）才生效，在那之前的语句和 .NET 调用照常执行。
            $restoreError = $null
            if (-not $firstInstall) {
                try {
                    if (-not (Test-Path -LiteralPath $destCfg) -or (Get-FileHash -LiteralPath $destCfg).Hash -ne $OriginalHash) {
                        [IO.File]::WriteAllBytes($destCfg, $original)
                        $restoredConfig = $true
                    }
                } catch {
                    $restoreError = "恢复 app-config.json 失败: $($_.Exception.Message)"
                }
            }
            # MSI 失败或被 Ctrl+C 中断时不会走到末尾的服务控制；若原服务在运行且被 MSI 停掉，尽力恢复启动。
            if (-not $msiCompleted -and $wasRunning) {
                $svcAfter = Get-Service -Name 'ProxiFyreService' -ErrorAction SilentlyContinue
                if ($svcAfter -and $svcAfter.Status -ne 'Running') {
                    try { Start-Service -Name 'ProxiFyreService' }
                    catch {
                        $svcErr = "恢复启动 ProxiFyreService 失败: $($_.Exception.Message)"
                        if ($msiError) { $msiError += "；$svcErr" } elseif (-not $restoreError) { $restoreError = $svcErr }
                    }
                }
            }
            if ($restoreError) {
                # 写回失败时同时报出 MSI 的错误，免得原因被覆盖。
                throw "$restoreError$(if ($msiError) { "；$msiError" })"
            }
        }
        if ($msiError) { throw $msiError }
    }

    $writeConfig = $firstInstall -or $ResetConfig
    if ($writeConfig) {
        $configObj = [ordered]@{
            logLevel  = "Info"
            bypassLan = $true
            dns       = [ordered]@{
                mode = "Direct"
            }
            proxies   = @(
                [ordered]@{
                    id                       = "karing-local"
                    enabled                  = $true
                    appNames                 = @($LauncherPath)
                    includeChildren          = $true
                    socks5ProxyEndpoint      = $Endpoint
                    socks5Transport          = "TCP"
                    supportedProtocols       = @("TCP", "UDP")
                    supportedAddressFamilies = @("IPv4")
                }
            )
            excludes  = @("karingService.exe", "karing.exe", "verge-mihomo.exe", "mihomo.exe", "clash-verge.exe", "xray.exe", "v2rayN.exe")
        }
        if (-not $firstInstall) {
            Copy-Item -LiteralPath $destCfg -Destination "$destCfg.bak" -Force
        }
        [IO.File]::WriteAllText($destCfg, ($configObj | ConvertTo-Json -Depth 6))
    }

    # 单纯更新脚本不打断已有连接。服务已在运行时，仅在写配置或恢复被 MSI 覆盖的配置后重载一次。
    $running = (Get-Service -Name 'ProxiFyreService' -ErrorAction SilentlyContinue).Status -eq 'Running'
    try {
        if ($running -and ($writeConfig -or $restoredConfig)) {
            Restart-Service -Name 'ProxiFyreService' -Force
        } elseif (-not $running -and ($wasRunning -or $StartService)) {
            Start-Service -Name 'ProxiFyreService'
        }
    } catch {
        $message = "ProxiFyreService 启动或重载失败，配置生效状态未确认。$($_.Exception.Message)"
        if (-not $firstInstall -and $ResetConfig) { $message += "原配置备份位于 $destCfg.bak。" }
        throw $message
    }
} catch {
    if ($ErrorFile) { [IO.File]::WriteAllText($ErrorFile, $_.Exception.Message) }
    throw
}
