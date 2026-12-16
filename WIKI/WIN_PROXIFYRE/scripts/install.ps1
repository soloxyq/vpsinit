#requires -Version 7.3
# Windows 11 原生单会话透明代理 (ProxiFyre 2.10.0 + WinpkFilter 3.6.2.1) 安装与配置脚本
# 用法:
#   pwsh -File .\install.ps1 -Check                             # 只读预检，不下载不修改系统
#   pwsh -File .\install.ps1 -StopProxifier -StartService       # 下载校验、停用 ProxifierDrv、单次 UAC 安装并启动服务
#   pwsh -File .\install.ps1 -ResetConfig -ProxyPort 3066       # 备份并重建已有配置，服务运行时重载

param(
    [switch]$Check,
    [switch]$StopProxifier,
    [switch]$StartService,
    [switch]$ResetConfig,
    [string]$ProxyHost = "127.0.0.1",
    [ValidateRange(1, 65535)][int]$ProxyPort = 3066,
    [string]$CacheDir = (Join-Path ([System.IO.Path]::GetTempPath()) "xq-wintun-pkgs")
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
# 提权子进程的工作目录是 System32，传给它和 .NET 的路径必须是绝对路径，且只能是文件系统路径。
if ([string]::IsNullOrWhiteSpace($CacheDir)) { throw "CacheDir 不能为空。" }
$cacheProvider = $null
try {
    $CacheDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($CacheDir, [ref]$cacheProvider, [ref]$null)
} catch {
    throw "CacheDir 路径无效 ($CacheDir): $($_.Exception.Message)"
}
if ($cacheProvider.Name -ne 'FileSystem') {
    throw "CacheDir 必须为文件系统路径: $CacheDir"
}

. (Join-Path $PSScriptRoot "xq_wintun.ps1")

$WinpkMsi = [ordered]@{
    Name   = "Windows.Packet.Filter.3.6.2.1.x64.msi"
    Url    = "https://github.com/wiresock/ndisapi/releases/download/v3.6.2/Windows.Packet.Filter.3.6.2.1.x64.msi"
    Bytes  = 819200
    Sha256 = "9c388c0b7f189f7fa98720bae2caecf7d64f30910838b80b438ecf8956b8502c"
    Signed = $true
}
$ProxiFyreMsi = [ordered]@{
    Name   = "ProxiFyre-2.10.0-win-x64.msi"
    Url    = "https://github.com/wiresock/proxifyre/releases/download/v2.10.0/ProxiFyre-2.10.0-win-x64.msi"
    Bytes  = 1937408
    Sha256 = "8e161a37c492cdaf6ccdacc41f7fe1f818a3e3037f65c39d1842a792cd6e7a31"
    Signed = $false
}

Write-Host "=== 1. 环境与依赖预检 ===" -ForegroundColor Cyan
if (-not [Environment]::Is64BitOperatingSystem -or $env:PROCESSOR_ARCHITECTURE -ne "AMD64") {
    throw "当前脚本仅针对 Windows x64 (AMD64)，检测到: $($env:PROCESSOR_ARCHITECTURE)"
}

$ndpRelease = (Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\NET Framework Setup\NDP\v4\Full" -ErrorAction SilentlyContinue).Release
if (-not $ndpRelease -or $ndpRelease -lt 461808) {
    throw "需要 .NET Framework 4.7.2 或更高版本 (Release >= 461808)，当前: $ndpRelease"
}
Write-Host "  [PASS] .NET Framework Release = $ndpRelease"

$vcFloor = [Version]"14.44.35211.0"
foreach ($dll in @("ucrtbase.dll", "msvcp140.dll", "msvcp140_atomic_wait.dll", "vcruntime140.dll", "vcruntime140_1.dll")) {
    $dllPath = Join-Path $env:WINDIR "System32\$dll"
    if (-not (Test-Path -LiteralPath $dllPath)) { throw "缺少运行库文件: $dllPath" }
    if ($dll -ne "ucrtbase.dll") {
        $rawVer = ((Get-Item -LiteralPath $dllPath).VersionInfo.FileVersion -split ' ')[0]
        if ([Version]$rawVer -lt $vcFloor) {
            throw "$dll 版本过低 ($rawVer)，需 >= $vcFloor"
        }
    }
}
Write-Host "  [PASS] Visual C++ x64 运行库 >= $vcFloor"

$cscPath = Join-Path $env:WINDIR "Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path -LiteralPath $cscPath)) { throw "未找到内置 C# 编译器: $cscPath" }
Write-Host "  [PASS] 内置 C# 编译器: $cscPath"

# 在普通窗口按 Ctrl+C 后，隐藏的提权安装仍在后台运行，并持有 install-admin.ps1 的安装锁，配置和服务可能正在变化。
# 这里先查一次，免得白弹一次 UAC；真正把关的是 install-admin.ps1，判断也和它一致：锁有人持有才算在装，持有者没释放
# 就退出（锁被遗弃）时照常安装。这里不建锁。提权进程建的锁，普通权限可能打不开，同样说明它还在。
$installLock = $null
$installRunning = $false
try {
    if ([Threading.Mutex]::TryOpenExisting('Global\XqWinTunInstall_v1', [ref]$installLock)) {
        $lockFree = $false
        try { $lockFree = $installLock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $lockFree = $true }
        if ($lockFree) { $installLock.ReleaseMutex() } else { $installRunning = $true }
    }
} catch [UnauthorizedAccessException] {
    $installRunning = $true
} finally {
    if ($installLock) { $installLock.Dispose() }
}
if ($installRunning) {
    throw "另一个提权安装仍在运行（在普通窗口按 Ctrl+C 后，隐藏的提权窗口会继续把安装做完）。请等它结束后再重新运行安装。"
}

# 在下载和 MSI 安装前确定配置来源，避免把 MSI 随附的初始文件当成用户配置。
$launcherDir = Join-Path $env:LOCALAPPDATA "xq-wintun"
$launcherExe = Join-Path $launcherDir "xq-tun-run.exe"
$configPath = Join-Path $env:ProgramFiles 'ProxiFyre\app-config.json'
$configHash = 'Missing'
if (Test-Path -LiteralPath $configPath) {
    $configHash = (Get-FileHash -LiteralPath $configPath).Hash
    if ($ResetConfig) {
        Write-Host "  [INFO] 将备份并重建 $configPath" -ForegroundColor Yellow
    } else {
        if ($PSBoundParameters.ContainsKey('ProxyHost') -or $PSBoundParameters.ContainsKey('ProxyPort')) {
            throw "已有 app-config.json。保留配置请省略 -ProxyHost 和 -ProxyPort，重建请显式加 -ResetConfig。"
        }
        $existing = Test-XqProxiFyreConfig -ConfigPath $configPath -LauncherPath $launcherExe -BeforeInstall
        if (-not $existing.Valid) {
            throw "原配置无效，安装已停止。请修复或使用 -ResetConfig 重建。$($existing.Reason)"
        }
        $ProxyHost = $existing.Host
        $ProxyPort = $existing.Port
        Write-Host "  [INFO] 保留 $configPath，沿用上游 $($existing.Endpoint)"
    }
} else {
    Write-Host "  [INFO] 将创建 $configPath"
}

# 启动壳每次都会重新编译，仍在运行的启动壳（含多路路由槽位副本）会锁住对应文件。以管理员身份运行的启动壳，
# 普通权限读不到它的进程路径，所以直接以写入方式试开文件（不写入内容）。只有共享冲突算占用，其他错误留给编译步骤报告。
$launchersToCheck = @()
if (Test-Path -LiteralPath $launcherExe) { $launchersToCheck += $launcherExe }
$routeLauncherDir = Join-Path $launcherDir 'routes'
if (Test-Path -LiteralPath $routeLauncherDir -PathType Container) {
    $launchersToCheck += @(Get-ChildItem -LiteralPath $routeLauncherDir -Filter 'xq-tun-run-*.exe' -File -ErrorAction SilentlyContinue | ForEach-Object { $_.FullName })
}
foreach ($candidateExe in $launchersToCheck) {
    $launcherBusy = $false
    try { [IO.File]::Open($candidateExe, 'Open', 'Write', 'ReadWrite, Delete').Dispose() }
    catch { $launcherBusy = $_.Exception.GetBaseException().HResult -in 0x80070020, 0x80070021 }
    if ($launcherBusy) {
        throw "$candidateExe 仍在使用中。请先退出所有 [TUN] 终端及经 xq_wintun run/start 启动的程序（包括以管理员身份打开的），再重新安装。"
    }
}

$up = Test-XqSocks5Upstream -ProxyHost $ProxyHost -ProxyPort $ProxyPort
if (-not ($up.Socks5Tcp -and $up.UdpAssociate)) {
    throw "上游 ${ProxyHost}:${ProxyPort} 探测失败: $($up.Error)"
}
Write-Host "  [PASS] 上游 ${ProxyHost}:${ProxyPort} SOCKS5 认证与 UDP ASSOCIATE 握手成功 (relay=$($up.RelayEndpoint)，未测试公网)"

if ($Check) {
    Write-Host "[OK] 只读预检全部通过 (-Check 模式未做任何更改)。" -ForegroundColor Green
    exit 0
}

Write-Host "=== 2. 下载并校验固定版本 MSI 安装包 ===" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
# 缓存目录名可能含方括号，不能把它拼进通配路径。
Get-ChildItem -LiteralPath $CacheDir -Filter 'install-admin-*.err' -File -ErrorAction SilentlyContinue |
    Remove-Item -Force -ErrorAction SilentlyContinue
$proxyUrl = "socks5://${ProxyHost}:${ProxyPort}"

foreach ($pkg in @($WinpkMsi, $ProxiFyreMsi)) {
    $dest = Join-Path $CacheDir $pkg.Name
    $needDownload = $true
    if (Test-Path -LiteralPath $dest) {
        $len = (Get-Item -LiteralPath $dest).Length
        $hash = (Get-FileHash -LiteralPath $dest -Algorithm SHA256).Hash
        if ($len -eq $pkg.Bytes -and $hash -eq $pkg.Sha256) {
            $needDownload = $false
            Write-Host "  [CACHE] 已存在且哈希一致: $($pkg.Name)"
        }
    }
    if ($needDownload) {
        $tmp = "$dest.part"
        Write-Host "  正在经 $proxyUrl 下载 $($pkg.Name) ..."
        Invoke-WebRequest -Uri $pkg.Url -OutFile $tmp -Proxy $proxyUrl -TimeoutSec 120
        $len = (Get-Item -LiteralPath $tmp).Length
        $hash = (Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash
        if ($len -ne $pkg.Bytes -or $hash -ne $pkg.Sha256) {
            Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
            throw "$($pkg.Name) 校验失败! 大小=$len (预期 $($pkg.Bytes)), SHA256=$hash (预期 $($pkg.Sha256))"
        }
        Move-Item -LiteralPath $tmp -Destination $dest -Force
    }
    if ($pkg.Signed) {
        # -FilePath 按通配符解析，目录名含方括号时找不到文件，什么也不返回，结果被误报为签名无效。
        $sig = Get-AuthenticodeSignature -LiteralPath $dest
        if ($sig.Status -ne "Valid") {
            throw "$($pkg.Name) Authenticode 数字签名无效: $($sig.Status)"
        }
        Write-Host "  [PASS] $($pkg.Name) SHA256 与数字签名校验通过 ($($sig.SignerCertificate.Subject))"
    } else {
        Write-Host "  [PASS] $($pkg.Name) SHA256 与字节长度校验通过"
    }
}

Write-Host "=== 3. 暂存编译驻留启动壳与状态托盘 ===" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $launcherDir -ErrorAction Stop | Out-Null
$trayExe       = Join-Path $launcherDir "xq-tun-tray.exe"
$csSource      = Join-Path $PSScriptRoot "xq-tun-run.cs"
$traySource    = Join-Path $PSScriptRoot "xq-tun-tray.cs"
$sourceScript  = Join-Path $PSScriptRoot "xq_wintun.ps1"
$controlScript = Join-Path $launcherDir "xq_wintun.ps1"

# 先在暂存目录完成编译，待 UAC 提权安装全部成功后再原子替换线上文件；
# 这样无论编译报错、取消 UAC 还是 MSI/重载失败，都不会留下半升级状态。
$stageDir      = Join-Path $launcherDir (".stage-" + [guid]::NewGuid().ToString('N'))
$stageLauncher = Join-Path $stageDir "xq-tun-run.exe"
$stageTray     = Join-Path $stageDir "xq-tun-tray.exe"
$oldTray       = @()
$installed     = $false
try {
    New-Item -ItemType Directory -Force -Path $stageDir -ErrorAction Stop | Out-Null

    & $cscPath /nologo /target:exe /optimize+ /out:$stageLauncher $csSource
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $stageLauncher)) {
        throw "编译 xq-tun-run.exe 失败 (exit code $LASTEXITCODE)"
    }
    Write-Host "  [PASS] 启动壳编译通过（已暂存，待提权成功后部署）"

    & $cscPath /nologo /target:winexe /optimize+ `
        /r:System.dll /r:System.Core.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.ServiceProcess.dll /r:System.Web.Extensions.dll `
        /out:$stageTray $traySource
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $stageTray)) {
        throw "编译 xq-tun-tray.exe 失败 (exit code $LASTEXITCODE)"
    }
    Write-Host "  [PASS] 状态托盘编译通过（已暂存，待提权成功后部署）"

    # 仅关闭本次要更新的当前会话托盘，避免提权期间 MSI/重载服务触发旧托盘误告警；若取消 UAC 或失败将在 finally 中恢复原托盘。
    $oldTray = @(Get-XqSessionProcess -Name 'xq-tun-tray')
    foreach ($tray in $oldTray) {
        Stop-Process -InputObject $tray -Force -ErrorAction Stop
        if (-not $tray.WaitForExit(3000)) { throw "等待旧托盘退出超时" }
    }

    Write-Host "=== 4. 执行提权安装 ===" -ForegroundColor Cyan
    $adminScript = Join-Path $PSScriptRoot 'install-admin.ps1'
    $options = @{
        WinpkPath = Join-Path $CacheDir $WinpkMsi.Name
        PfPath = Join-Path $CacheDir $ProxiFyreMsi.Name
        LauncherPath = $launcherExe
        Endpoint = ("{0}:{1}" -f $ProxyHost, $ProxyPort)
        OriginalHash = $configHash
        ResetConfig = [int]$ResetConfig.IsPresent
        StopProxifier = [int]$StopProxifier.IsPresent
        StartService = [int]$StartService.IsPresent
    }
    if (([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        & $adminScript @options
    } else {
        Write-Host "  即将请求管理员权限 (UAC) 完成安装 ..." -ForegroundColor Yellow
        $errorFile = Join-Path $CacheDir ("install-admin-{0}.err" -f [guid]::NewGuid().ToString('N'))
        $options.ErrorFile = $errorFile
        try {
            $argList = @('-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', ('"{0}"' -f $adminScript))
            foreach ($item in $options.GetEnumerator()) {
                $argList += "-$($item.Key)", ('"{0}"' -f $item.Value)
            }
            $proc = Start-Process -FilePath "$PSHOME\pwsh.exe" -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList $argList
            if ($proc.ExitCode -ne 0) {
                $detail = if (Test-Path -LiteralPath $errorFile) { [IO.File]::ReadAllText($errorFile).Trim() }
                if ($detail) { throw $detail }
                $message = "提权安装失败 (exit code $($proc.ExitCode))，配置和服务状态未确认。"
                if ($ResetConfig -and $configHash -ne 'Missing') { $message += "如已重置，原配置备份位于 $configPath.bak。" }
                throw $message
            }
        } finally {
            Remove-Item -LiteralPath $errorFile -Force -ErrorAction SilentlyContinue
        }
    }

    Write-Host "=== 5. 提交部署启动壳、托盘与控制脚本 ===" -ForegroundColor Cyan
    Move-Item -LiteralPath $stageLauncher -Destination $launcherExe -Force -ErrorAction Stop
    Write-Host "  [PASS] 已部署: $launcherExe"
    if (Test-Path -LiteralPath $routeLauncherDir -PathType Container) {
        $slotExes = @(Get-ChildItem -LiteralPath $routeLauncherDir -Filter 'xq-tun-run-*.exe' -File -ErrorAction SilentlyContinue)
        foreach ($slotExe in $slotExes) {
            Copy-Item -LiteralPath $launcherExe -Destination $slotExe.FullName -Force -ErrorAction Stop
        }
        if ($slotExes.Count -gt 0) {
            Write-Host ("  [PASS] 已同步更新 {0} 个路由槽位启动壳副本" -f $slotExes.Count)
        }
    }

    Move-Item -LiteralPath $stageTray -Destination $trayExe -Force -ErrorAction Stop
    Write-Host "  [PASS] 已部署: $trayExe"

    # 托盘的终端菜单要加载这份脚本，必须和刚编译的托盘同步更新。
    if ((Test-Path -LiteralPath $controlScript) -and
        (Get-FileHash -LiteralPath $controlScript).Hash -ne (Get-FileHash -LiteralPath $sourceScript).Hash) {
        Copy-Item -LiteralPath $controlScript -Destination "$controlScript.bak" -Force -ErrorAction Stop
        Write-Host "  [INFO] 原控制脚本与仓库版本不同，已备份到: $controlScript.bak"
    }
    Copy-Item -LiteralPath $sourceScript -Destination $controlScript -Force -ErrorAction Stop
    Write-Host "  [PASS] 已部署: $controlScript"
    $installed = $true
} finally {
    if (Test-Path -LiteralPath $stageDir) {
        Remove-Item -LiteralPath $stageDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    if ($installed -or $oldTray.Count) {
        try { Start-XqTrayIfAvailable }
        catch { Write-Warning "未能恢复托盘。可在服务运行后执行 xq_wintun tray。$($_.Exception.Message)" }
    }
}

Write-Host "[OK] 部署完成!" -ForegroundColor Green
xq_wintun status
