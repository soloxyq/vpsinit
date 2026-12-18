#requires -Version 7.4
# 由 setup.ps1 校验本脚本后在提权进程中执行。
param(
    [string]$PackageDir,
    $Vc,
    $Clash,
    [string]$ConfigSource,
    [string]$ConfigHash,
    [string]$OriginalHash,
    [string]$Stamp
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Off

function Install-XqProgram($Package, [string]$Arguments) {
    $staged = Join-Path $stage $Package.Name
    Copy-Item -LiteralPath (Join-Path $PackageDir $Package.Name) -Destination $staged
    if ((Get-Item -LiteralPath $staged).Length -ne $Package.Bytes -or
        (Get-FileHash -LiteralPath $staged -Algorithm SHA256).Hash -ne $Package.Sha256 -or
        ($Package.Signed -and (Get-AuthenticodeSignature -LiteralPath $staged).Status -ne 'Valid')) {
        throw "$($Package.Name) 安装文件复验失败。"
    }
    Unblock-File -LiteralPath $staged -ErrorAction Stop
    (Start-Process -FilePath $staged -ArgumentList $Arguments -Wait -PassThru).ExitCode
}

function Set-XqServiceConfig {
    $dir = Join-Path $env:ProgramFiles 'ProxiFyre'
    $dest = Join-Path $dir 'app-config.json'
    $temp = "$dest.$([guid]::NewGuid().ToString('N')).tmp"
    $bytes = [IO.File]::ReadAllBytes($ConfigSource)
    if ([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes)) -ne $ConfigHash) {
        throw '待写入的配置已改变。'
    }
    $held = $false
    $lock = [Threading.Mutex]::new($false, 'Global\XqWinTunConfig_v1')
    try {
        try { $held = $lock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $held = $true }
        if (-not $held) { throw '配置正在被其他程序写入。' }
        $hash = if ([IO.File]::Exists($dest)) { (Get-FileHash -LiteralPath $dest).Hash } else { 'Missing' }
        if ($hash -ne $OriginalHash) { throw '预检后配置已改变。' }
        [void][IO.Directory]::CreateDirectory($dir)
        [IO.File]::WriteAllBytes($temp, $bytes)
        $svc = Get-Service -Name ProxiFyreService -ErrorAction SilentlyContinue
        if ($svc.Status -eq 'Running') { Stop-Service -Name ProxiFyreService -Force }
        if ($hash -eq 'Missing') {
            [IO.File]::Move($temp, $dest)
        } else {
            [IO.File]::Replace($temp, $dest, "$dest.bak-$Stamp")
        }
    } finally {
        if ($held) { $lock.ReleaseMutex() }
        $lock.Dispose()
        Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue
    }
}

$stage = Join-Path $env:ProgramFiles ('xq-setup-' + [guid]::NewGuid().ToString('N'))
$hint = '请检查管理员权限和安装包文件。'
try {
    # 随机新目录沿用 Program Files 的写入限制。
    if ($Vc -or $Clash) { $null = New-Item -ItemType Directory -Path $stage }
    if ($Vc) {
        $hint = 'VC++ 安装文件复验或启动失败，请重新复制安装包。'
        $code = Install-XqProgram $Vc '/install /quiet /norestart'
        if ($code -notin 0, 1638, 3010, 1641) {
            $hint = "VC++ 安装失败（退出码 $code），请重启后重试。"
            throw $hint
        }
    }
    if ($Clash) {
        $hint = 'Clash Verge 安装文件复验或启动失败，请重新复制安装包。'
        $code = Install-XqProgram $Clash '/S'
        $hint = "Clash Verge 安装失败（退出码 $code），请检查 WebView2 和安装目录后重试。"
        $entry = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Clash Verge' -ErrorAction SilentlyContinue
        $installed = ($entry.DisplayVersion -split '\+', 2)[0]
        if (-not $entry.InstallLocation -or -not [string]::Equals($installed, $Clash.Version, [StringComparison]::OrdinalIgnoreCase) -or
            -not [IO.File]::Exists((Join-Path $entry.InstallLocation.Trim('"') 'clash-verge.exe'))) {
            throw $hint
        }
    }
    if ($ConfigSource) {
        $hint = 'app-config.json 写入失败，请关闭其他配置窗口并重新安装。'
        Set-XqServiceConfig
    }
} catch {
    if ($_.Exception.Message -eq $hint) { throw }
    throw "$hint $($_.Exception.Message)"
} finally {
    if ($Vc -or $Clash) { Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue }
}
