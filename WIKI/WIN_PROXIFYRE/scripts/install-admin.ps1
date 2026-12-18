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
    [int]$StartService
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Off
# 固定版本 MSI 清单（在提权上下文内二次校验并复制到管理员独占目录后才交给 msiexec，防止 UAC 等待期 %TEMP% 篡改）
$WinpkVersion = [Version]'3.6.2.1'
$WinpkExpected = @{
    Name   = "Windows.Packet.Filter.$WinpkVersion.x64.msi"
    Bytes  = 819200
    Sha256 = '9c388c0b7f189f7fa98720bae2caecf7d64f30910838b80b438ecf8956b8502c'
    Signed = $true
}
$PfVersion = [Version]'2.10.0'
$PfExpected = @{
    Name   = "ProxiFyre-$PfVersion-win-x64.msi"
    Bytes  = 1937408
    Sha256 = '8e161a37c492cdaf6ccdacc41f7fe1f818a3e3037f65c39d1842a792cd6e7a31'
    Signed = $false
}

function Copy-VerifiedMsiToStaging {
    param(
        [Parameter(Mandatory)][string]$SourcePath,
        [Parameter(Mandatory)][hashtable]$Expected,
        [Parameter(Mandatory)][string]$StagingDir
    )
    if (-not [IO.Path]::IsPathFullyQualified($SourcePath) -or -not (Test-Path -LiteralPath $SourcePath -PathType Leaf)) {
        throw "$($Expected.Name) 不存在或路径无效: $SourcePath"
    }
    if (-not (Test-Path -LiteralPath $StagingDir -PathType Container)) {
        New-Item -ItemType Directory -Path $StagingDir -Force -ErrorAction Stop | Out-Null
    }
    $staged = Join-Path $StagingDir $Expected.Name
    Copy-Item -LiteralPath $SourcePath -Destination $staged -Force -ErrorAction Stop
    $len = (Get-Item -LiteralPath $staged -ErrorAction Stop).Length
    $hash = (Get-FileHash -LiteralPath $staged -Algorithm SHA256 -ErrorAction Stop).Hash
    if ($len -ne $Expected.Bytes -or $hash -ine $Expected.Sha256) {
        throw "$($Expected.Name) 提权复验失败! 大小=$len (预期 $($Expected.Bytes)), SHA256=$hash (预期 $($Expected.Sha256))"
    }
    if ($Expected.Signed) {
        $sig = Get-AuthenticodeSignature -LiteralPath $staged
        if (-not $sig -or $sig.Status -ne 'Valid') {
            $status = if ($sig) { $sig.Status } else { 'Unknown' }
            throw "$($Expected.Name) 提权复验 Authenticode 数字签名无效: $status"
        }
    }
    return $staged
}

# 同一时间只允许一个提权安装。在普通窗口按 Ctrl+C 后，隐藏的提权进程仍会做完 MSI 和服务操作；这时再装，两次安装会同时
# 操作 MSI、配置和服务，各自的恢复逻辑也会互相干扰。拿不到锁就在任何改动之前停下。锁名须与 install.ps1 的预检一致；
# 持有它的进程一退出，锁就随之消失。
$installLock = $null
$configLock = $null
$ownsConfigLock = $false
$msiStageDir = $null
try {
    $busyMessage = '另一个提权安装仍在运行，本次未改动 ProxiFyre 的配置和服务。请等它结束后再重新运行安装。'
    # 别的令牌（例如另一个用户）建的锁，本进程可能打不开，同样说明那个安装还在。
    try { $installLock = [Threading.Mutex]::new($false, 'Global\XqWinTunInstall_v1') }
    catch [UnauthorizedAccessException] { throw $busyMessage }
    $ownsLock = $false
    # 上一个持有者没释放就退出时，锁转归本进程，照常安装。
    try { $ownsLock = $installLock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $ownsLock = $true }
    if (-not $ownsLock) {
        $installLock.Dispose()
        $installLock = $null
        throw $busyMessage
    }

    # MSI 和重置操作都可能改写配置，与托盘及 route sync-pf 共用写入锁。
    $configBusy = '配置锁已被占用或无法打开，本次未改动 ProxiFyre 的配置和服务。请稍后重试。'
    try { $configLock = [Threading.Mutex]::new($false, 'Global\XqWinTunConfig_v1') }
    catch [UnauthorizedAccessException], [Threading.WaitHandleCannotBeOpenedException] { throw $configBusy }
    try { $ownsConfigLock = $configLock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $ownsConfigLock = $true }
    if (-not $ownsConfigLock) { throw $configBusy }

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
    $drvVer = if (Test-Path -LiteralPath $drvFile) { ((Get-Item -LiteralPath $drvFile).VersionInfo.FileVersion -split ' ')[0] -as [Version] }
    $needWinpk = (-not $ndis) -or (-not $drvVer) -or ($drvVer -lt $WinpkVersion)
    $pfExe = Join-Path $installDir 'ProxiFyre.exe'
    $pfVer = if (Test-Path -LiteralPath $pfExe) { ((Get-Item -LiteralPath $pfExe).VersionInfo.FileVersion -split ' ')[0] -as [Version] }
    $needPf = (-not $pfVer) -or ($pfVer -lt $PfVersion)
    if ($needWinpk -or $needPf) {
        $msiStageDir = Join-Path $env:ProgramFiles ("xq-wintun-msi-stage-" + [guid]::NewGuid().ToString('N'))
    }
    if ($needWinpk) {
        $stagedWinpk = Copy-VerifiedMsiToStaging -SourcePath $WinpkPath -Expected $WinpkExpected -StagingDir $msiStageDir
        $msiArgs1 = "/i `"$stagedWinpk`" /qn /norestart"
        $p1 = Start-Process -FilePath "msiexec.exe" -ArgumentList $msiArgs1 -Wait -PassThru
        if ($p1.ExitCode -notin @(0, 3010)) { throw "WinpkFilter MSI 安装失败: $($p1.ExitCode)" }
    }

    $restoredConfig = $false
    if ($needPf) {
        $stagedPf = Copy-VerifiedMsiToStaging -SourcePath $PfPath -Expected $PfExpected -StagingDir $msiStageDir
        # 卸载后可能仍留有用户配置。MSI 写入示例文件、安装失败或被 Ctrl+C 中断时都要保留原始内容。
        if (-not $firstInstall) { $original = [IO.File]::ReadAllBytes($destCfg) }
        $msiError = $null
        $msiCompleted = $false
        try {
            $msiArgs2 = "/i `"$stagedPf`" /qn /norestart"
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
            excludes  = @("karingService.exe", "karing.exe", "verge-mihomo.exe", "verge-mihomo-alpha.exe", "mihomo.exe", "clash-verge.exe", "xray.exe", "v2rayN.exe")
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
} finally {
    if ($msiStageDir -and (Test-Path -LiteralPath $msiStageDir)) {
        Remove-Item -LiteralPath $msiStageDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    # Ctrl+C 会跳过 catch，但仍执行这里。释放失败（理应不会）时不掩盖原错误；关闭句柄或进程退出后，下一个安装照样拿得到锁。
    if ($configLock) {
        if ($ownsConfigLock) { try { $configLock.ReleaseMutex() } catch { } }
        $configLock.Dispose()
    }
    if ($installLock) {
        try { $installLock.ReleaseMutex() } catch { }
        $installLock.Dispose()
    }
}
