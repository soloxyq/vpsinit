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
        # 卸载后可能仍留有用户配置。MSI 写入示例文件或安装失败时也要保留原始内容。
        if (-not $firstInstall) { $original = [IO.File]::ReadAllBytes($destCfg) }
        $msiError = $null
        try {
            $msiArgs2 = "/i `"$PfPath`" /qn /norestart"
            $p2 = Start-Process -FilePath "msiexec.exe" -ArgumentList $msiArgs2 -Wait -PassThru
            if ($p2.ExitCode -notin @(0, 3010)) { throw "ProxiFyre MSI 安装失败: $($p2.ExitCode)" }
        } catch {
            $msiError = $_.Exception.Message
        }
        if (-not $firstInstall -and (-not (Test-Path -LiteralPath $destCfg) -or
                (Get-FileHash -LiteralPath $destCfg).Hash -ne $OriginalHash)) {
            # 写回失败时同时报出 MSI 的错误，免得原因被覆盖。
            try { [IO.File]::WriteAllBytes($destCfg, $original) }
            catch { throw "恢复 app-config.json 失败: $($_.Exception.Message)$(if ($msiError) { "；$msiError" })" }
            $restoredConfig = $true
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
            excludes  = @("karingService.exe", "karing.exe", "xray.exe", "v2rayN.exe")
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
