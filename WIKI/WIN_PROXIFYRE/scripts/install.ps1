#requires -Version 7.3
# Windows 11 原生单会话透明代理 (ProxiFyre 2.10.0 + WinpkFilter 3.6.2.1) 安装与配置脚本
# 用法:
#   pwsh -File .\install.ps1 -Check                             # 只读预检，不下载不修改系统
#   pwsh -File .\install.ps1 -StopProxifier -StartService       # 下载校验、停用 ProxifierDrv、单次 UAC 安装并启动服务

param(
    [switch]$Check,
    [switch]$StopProxifier,
    [switch]$StartService,
    [string]$ProxyHost = "127.0.0.1",
    [int]$ProxyPort = 3066,
    [string]$CacheDir = (Join-Path ([System.IO.Path]::GetTempPath()) "xq-wintun-pkgs")
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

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

$up = Test-XqSocks5Upstream -ProxyHost $ProxyHost -ProxyPort $ProxyPort
if (-not ($up.Socks5Tcp -and $up.UdpAssociate)) {
    throw "上游 ${ProxyHost}:${ProxyPort} 探测失败: $($up.Error)"
}
Write-Host "  [PASS] 上游 SOCKS5 TCP + UDP ASSOCIATE 正常 (relay=$($up.RelayEndpoint))"

if ($Check) {
    Write-Host "[OK] 只读预检全部通过 (-Check 模式未做任何更改)。" -ForegroundColor Green
    exit 0
}

function Get-FileSha256Hex([string]$Path) {
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $fs = [System.IO.File]::OpenRead($Path)
        try {
            return ([BitConverter]::ToString($sha.ComputeHash($fs)).Replace("-", "").ToLowerInvariant())
        } finally {
            $fs.Dispose()
        }
    } finally {
        $sha.Dispose()
    }
}

Write-Host "=== 2. 下载并校验固定版本 MSI 安装包 ===" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $CacheDir | Out-Null
$proxyUrl = "http://${ProxyHost}:${ProxyPort}"

foreach ($pkg in @($WinpkMsi, $ProxiFyreMsi)) {
    $dest = Join-Path $CacheDir $pkg.Name
    $needDownload = $true
    if (Test-Path -LiteralPath $dest) {
        $len = (Get-Item -LiteralPath $dest).Length
        $hash = Get-FileSha256Hex $dest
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
        $hash = Get-FileSha256Hex $tmp
        if ($len -ne $pkg.Bytes -or $hash -ne $pkg.Sha256) {
            Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
            throw "$($pkg.Name) 校验失败! 大小=$len (预期 $($pkg.Bytes)), SHA256=$hash (预期 $($pkg.Sha256))"
        }
        Move-Item -LiteralPath $tmp -Destination $dest -Force
    }
    if ($pkg.Signed) {
        $sig = Get-AuthenticodeSignature -FilePath $dest
        if ($sig.Status -ne "Valid") {
            throw "$($pkg.Name) Authenticode 数字签名无效: $($sig.Status)"
        }
        Write-Host "  [PASS] $($pkg.Name) SHA256 与数字签名校验通过 ($($sig.SignerCertificate.Subject))"
    } else {
        Write-Host "  [PASS] $($pkg.Name) SHA256 与字节长度校验通过"
    }
}

Write-Host "=== 3. 编译驻留启动壳与状态托盘，部署控制脚本 xq_wintun.ps1 ===" -ForegroundColor Cyan
$launcherDir = Join-Path $env:LOCALAPPDATA "xq-wintun"
New-Item -ItemType Directory -Force -Path $launcherDir | Out-Null
$launcherExe = Join-Path $launcherDir "xq-tun-run.exe"
$trayExe     = Join-Path $launcherDir "xq-tun-tray.exe"
$csSource    = Join-Path $PSScriptRoot "xq-tun-run.cs"
$traySource  = Join-Path $PSScriptRoot "xq-tun-tray.cs"

Get-Process -Name "xq-tun-tray" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 200

& $cscPath /nologo /target:exe /optimize+ /out:$launcherExe $csSource
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $launcherExe)) {
    throw "编译 xq-tun-run.exe 失败 (exit code $LASTEXITCODE)"
}
Write-Host "  [PASS] 已生成: $launcherExe"

& $cscPath /nologo /target:winexe /optimize+ `
    /r:System.dll /r:System.Core.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.ServiceProcess.dll /r:System.Web.Extensions.dll `
    /out:$trayExe $traySource
if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $trayExe)) {
    throw "编译 xq-tun-tray.exe 失败 (exit code $LASTEXITCODE)"
}
Write-Host "  [PASS] 已生成: $trayExe"

# 托盘的终端菜单要加载这份脚本，必须和刚编译的托盘同步更新。
$sourceScript  = Join-Path $PSScriptRoot "xq_wintun.ps1"
$controlScript = Join-Path $launcherDir "xq_wintun.ps1"
if ((Test-Path -LiteralPath $controlScript) -and
    (Get-FileHash -LiteralPath $controlScript).Hash -ne (Get-FileHash -LiteralPath $sourceScript).Hash) {
    Copy-Item -LiteralPath $controlScript -Destination "$controlScript.bak" -Force
    Write-Host "  [INFO] 原控制脚本与仓库版本不同，已备份到: $controlScript.bak"
}
Copy-Item -LiteralPath $sourceScript -Destination $controlScript -Force
Write-Host "  [PASS] 已部署: $controlScript"

Write-Host "=== 4. 生成 app-config.json 并执行提权安装 ===" -ForegroundColor Cyan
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
            appNames                 = @($launcherExe)
            includeChildren          = $true
            socks5ProxyEndpoint      = "${ProxyHost}:${ProxyPort}"
            socks5Transport          = "TCP"
            supportedProtocols       = @("TCP", "UDP")
            supportedAddressFamilies = @("IPv4")
        }
    )
    excludes  = @("karingService.exe", "karing.exe", "xray.exe", "v2rayN.exe")
}
$stagedConfig = Join-Path $CacheDir "app-config.staged.json"
[System.IO.File]::WriteAllText($stagedConfig, ($configObj | ConvertTo-Json -Depth 6), [System.Text.UTF8Encoding]::new($false))

$winpkPath = Join-Path $CacheDir $WinpkMsi.Name
$pfPath    = Join-Path $CacheDir $ProxiFyreMsi.Name
$adminScript = Join-Path $CacheDir "elevated-install.ps1"

$adminTemplate = @'
param(
    [string]$WinpkPath,
    [string]$PfPath,
    [string]$StagedConfig,
    [int]$DoStopProxifier,
    [int]$DoStartService
)
$ErrorActionPreference = "Stop"

if ($DoStopProxifier -eq 1) {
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

$pfExe = "C:\Program Files\ProxiFyre\ProxiFyre.exe"
$needPf = (-not (Test-Path -LiteralPath $pfExe)) -or ([Version]((Get-Item -LiteralPath $pfExe).VersionInfo.FileVersion -split ' ')[0] -lt [Version]"2.10.0")
if ($needPf) {
    $msiArgs2 = "/i `"$PfPath`" /qn /norestart"
    $p2 = Start-Process -FilePath "msiexec.exe" -ArgumentList $msiArgs2 -Wait -PassThru
    if ($p2.ExitCode -notin @(0, 3010)) { throw "ProxiFyre MSI 安装失败: $($p2.ExitCode)" }
}

$destCfg = "C:\Program Files\ProxiFyre\app-config.json"
if (Test-Path -LiteralPath $destCfg) {
    Copy-Item -LiteralPath $destCfg -Destination "$destCfg.bak" -Force
}
Copy-Item -LiteralPath $StagedConfig -Destination $destCfg -Force

if ($DoStartService -eq 1) {
    Restart-Service -Name "ProxiFyreService" -Force
}
'@

[System.IO.File]::WriteAllText($adminScript, $adminTemplate, [System.Text.UTF8Encoding]::new($true))

$stopFlag  = if ($StopProxifier) { 1 } else { 0 }
$startFlag = if ($StartService)  { 1 } else { 0 }
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if ($isAdmin) {
    & $adminScript -WinpkPath $winpkPath -PfPath $pfPath -StagedConfig $stagedConfig -DoStopProxifier $stopFlag -DoStartService $startFlag
} else {
    Write-Host "  即将请求管理员权限 (UAC) 完成 MSI 安装与配置写入，请在弹窗点击'是' ..." -ForegroundColor Yellow
    $argList = @(
        "-NoProfile",
        "-ExecutionPolicy", "Bypass",
        "-File", "`"$adminScript`"",
        "-WinpkPath", "`"$winpkPath`"",
        "-PfPath", "`"$pfPath`"",
        "-StagedConfig", "`"$stagedConfig`"",
        "-DoStopProxifier", "$stopFlag",
        "-DoStartService", "$startFlag"
    )
    $proc = Start-Process -FilePath "powershell.exe" -Verb RunAs -Wait -PassThru -ArgumentList $argList
    if ($proc.ExitCode -ne 0) {
        throw "提权安装步骤失败 (exit code $($proc.ExitCode))"
    }
}

Write-Host "[OK] 部署完成!" -ForegroundColor Green
# 第 3 步为替换 exe 结束了旧托盘；服务仍在运行时 (含 -StartService) 恢复托盘，否则直接返回。
Start-XqTrayIfAvailable
xq_wintun status
