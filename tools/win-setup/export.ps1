#requires -Version 7.4
param(
    [string]$OutDir = (Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) ('XQ一键安装包-' + (Get-Date -Format 'yyyyMMdd-HHmm'))),
    [securestring]$Password,
    [string]$CacheDir = (Join-Path ([IO.Path]::GetTempPath()) 'xq-wintun-pkgs'),
    [string]$DocumentsDir = [Environment]::GetFolderPath('MyDocuments')
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
trap {
    $message = $_.Exception.Message -replace '[\r\n]+', ' '
    Write-Host "[失败] $message" -ForegroundColor Red
    exit 1
}
. (Join-Path $PSScriptRoot 'package.ps1')
$tools = Split-Path -Parent $PSScriptRoot
$scripts = Join-Path (Split-Path -Parent $tools) 'WIKI\WIN_PROXIFYRE\scripts'
. (Join-Path $scripts 'xq_wintun.ps1')

function Test-XqInstaller {
    param([string]$Path, $Package)
    return ([IO.File]::Exists($Path) -and (Get-Item -LiteralPath $Path).Length -eq $Package.Bytes -and
        (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -eq $Package.Sha256)
}

function Get-XqInstaller {
    param($Package, [string]$Proxy)
    foreach ($dir in $tools, $CacheDir) {
        $path = Join-Path $dir $Package.Name
        if (Test-XqInstaller $path $Package) { return $path }
    }
    if (-not $Package.Url) { throw '缺少指定版本的本地安装程序。' }
    $null = [IO.Directory]::CreateDirectory($CacheDir)
    $tmp = Join-Path $CacheDir ([guid]::NewGuid().ToString('N') + '-' + $Package.Name)
    try {
        Invoke-WebRequest -Uri $Package.Url -OutFile $tmp -Proxy $Proxy -TimeoutSec 120
        if (-not (Test-XqInstaller $tmp $Package)) { throw '下载校验失败。' }
        [IO.File]::Move($tmp, $path, $true)
    } finally { [IO.File]::Delete($tmp) }
    return $path
}

function Read-XqCache {
    param([string]$Path)
    $previous = Read-XqFileBytes $Path
    for ($i = 0; $i -lt 4; $i++) {
        Start-Sleep -Milliseconds 100
        $bytes = Read-XqFileBytes $Path
        if ([Linq.Enumerable]::SequenceEqual($previous, $bytes)) { return ,$bytes }
        $previous = $bytes
    }
    throw 'cache.db 仍在变化。'
}

function Add-XqZipFile {
    param([string]$Name, [byte[]]$Bytes)
    $entry = $zip.CreateEntry($Name, [IO.Compression.CompressionLevel]::Fastest)
    $stream = $entry.Open()
    try { $stream.Write($Bytes, 0, $Bytes.Length) }
    finally { $stream.Dispose() }
}

function New-XqConfigZip {
    $memory = [IO.MemoryStream]::new()
    try {
        $zip = [IO.Compression.ZipArchive]::new($memory, 'Create', $true)
        try {
            foreach ($name in 'verge.yaml', 'config.yaml', 'profiles.yaml', 'dns_config.yaml', 'cache.db',
                          '.update-interval-migrated', '.encryption_key', 'Country.mmdb', 'ASN.mmdb', 'geoip.dat', 'geosite.dat') {
                $path = Join-Path $dataDir $name
                if (-not [IO.File]::Exists($path) -and $name -notin $required) { continue }
                if ($name -eq 'cache.db') { Add-XqZipFile "clash-verge/$name" (Read-XqCache $path) }
                else { Add-XqZipFile "clash-verge/$name" (Read-XqFileBytes $path) }
            }
            foreach ($folder in 'profiles', 'providers') {
                $path = Join-Path $dataDir $folder
                if (-not [IO.Directory]::Exists($path)) { continue }
                foreach ($file in Get-ChildItem -LiteralPath $path -Force -File -Recurse) {
                    $name = [IO.Path]::GetRelativePath($dataDir, $file.FullName).Replace('\','/')
                    if ($name -like '*.bak*' -or $file.Attributes -band [IO.FileAttributes]::ReparsePoint) { continue }
                    Add-XqZipFile "clash-verge/$name" (Read-XqFileBytes $file.FullName)
                }
            }

            $json = Convert-XqConfigPaths $config | ConvertTo-Json -Depth 100 -Compress
            Add-XqZipFile 'app-config.json' ([Text.Encoding]::UTF8.GetBytes($json))
            Add-XqZipFile 'routes.json' $routeBytes
            $json = ConvertTo-Json -InputObject $selections -Compress
            Add-XqZipFile 'selections.json' ([Text.Encoding]::UTF8.GetBytes($json))
            $optional = @(
                (Join-Path $env:LOCALAPPDATA 'ProxiFyreUI\ui-settings.json')
                (Join-Path $DocumentsDir 'PowerShell\Microsoft.PowerShell_profile.ps1')
                (Join-Path $DocumentsDir 'PowerShell\xq_common.ps1')
            )
            foreach ($path in $optional) {
                if ([IO.File]::Exists($path)) {
                    Add-XqZipFile ([IO.Path]::GetFileName($path)) (Read-XqFileBytes $path)
                }
            }
        } finally { $zip.Dispose() }
        return ,($memory.ToArray())
    } finally { $memory.Dispose() }
}

$OutDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutDir)
$OutDir = [IO.Path]::TrimEndingDirectorySeparator($OutDir)
$CacheDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($CacheDir)
$DocumentsDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DocumentsDir)
if (Test-Path -LiteralPath $OutDir) { throw '导出目录已存在，请换一个新目录。' }
$parent = [IO.Directory]::GetParent($OutDir)
for ($dir = $parent; $dir; $dir = $dir.Parent) {
    if (Test-Path -LiteralPath (Join-Path $dir.FullName '.git')) {
        throw '不能在 Git 工作树内导出，请换到仓库之外的目录。'
    }
}

$dataDir = Join-Path $env:APPDATA 'io.github.clash-verge-rev.clash-verge-rev'
$required = @('verge.yaml', 'config.yaml', 'profiles.yaml')
foreach ($name in $required) {
    if (-not [IO.File]::Exists((Join-Path $dataDir $name))) {
        throw "Clash Verge 数据目录缺少 $name，请先完成配置。"
    }
}

# 复用现有校验。若校验期间文件已改写，停止导出，避免混用两份配置。
$appPath = Join-Path $env:ProgramFiles 'ProxiFyre\app-config.json'
$routesPath = Join-Path $env:LOCALAPPDATA 'xq-wintun\routes.json'
try {
    $configBytes = Read-XqFileBytes $appPath
    $main = Test-XqProxiFyreConfig -ConfigPath $appPath
    if (-not $main.Valid) { throw $main.Reason }
    if (-not [Linq.Enumerable]::SequenceEqual($configBytes, (Read-XqFileBytes $appPath))) {
        throw '校验期间配置已改变。'
    }
    $config = [Text.Encoding]::UTF8.GetString($configBytes).TrimStart([char]0xfeff) | ConvertFrom-Json
} catch { throw "请检查 ProxiFyre 的 app-config.json 和 WIN TUN 启动壳后重试。原因：$($_.Exception.Message)" }
try {
    $routeBytes = Read-XqFileBytes $routesPath
    $routes = Get-XqRoutesConfig -RoutesPath $routesPath
    if (-not [Linq.Enumerable]::SequenceEqual($routeBytes, (Read-XqFileBytes $routesPath))) {
        throw '配置已改变。'
    }
} catch { throw "无法读取 WIN TUN 路由，请检查 routes.json 后重试。原因：$($_.Exception.Message)" }
try {
    $controller = Resolve-XqMihomoController -RoutesConfig $routes
    if (-not $controller) { throw '找不到控制器。' }
    $response = Invoke-XqMihomoApi -Method GET -Path '/proxies' -Controller $controller
    if (-not $response.proxies) { throw '控制器响应无效。' }
    $selections = [Collections.Generic.Dictionary[string,string]]::new([StringComparer]::Ordinal)
    foreach ($group in $response.proxies.PSObject.Properties) {
        if ($group.Value.type -eq 'Selector') { $selections[$group.Name] = $group.Value.now }
    }
} catch { throw '无法读取 Mihomo 控制器，请启动 Clash Verge 后重试。' }
$deployed = Join-Path $env:LOCALAPPDATA 'xq-wintun\xq_wintun.ps1'
if ([IO.File]::Exists($deployed) -and
    (Get-FileHash -LiteralPath $deployed).Hash -ne (Get-FileHash -LiteralPath (Join-Path $scripts 'xq_wintun.ps1')).Hash) {
    Write-Warning '本机 xq_wintun.ps1 与仓库版本不同，安装包使用仓库版本。'
}

if (-not $Password) {
    $Password = Read-Host '设置安装包密码（至少 8 个字符）' -AsSecureString
    $confirm = Read-Host '再输入一次密码' -AsSecureString
    $first = ConvertTo-XqPasswordBytes $Password
    $second = ConvertTo-XqPasswordBytes $confirm
    try {
        if (-not [Linq.Enumerable]::SequenceEqual($first, $second)) { throw '两次密码不同，请重新导出。' }
    } finally {
        [Array]::Clear($first)
        [Array]::Clear($second)
        $confirm.Dispose()
    }
}
if ($Password.Length -lt 8) { throw '密码至少需要 8 个字符。' }

$stage = Join-Path $parent.FullName ('.xq-export-' + [guid]::NewGuid().ToString('N'))
$app = Join-Path $stage 'app'
$packages = Join-Path $app 'packages'
$winTun = Join-Path $app 'xq-wintun'
$failure = '无法创建导出目录，请检查写入权限和剩余空间。'
try {
    $null = [IO.Directory]::CreateDirectory($packages)
    $null = [IO.Directory]::CreateDirectory($winTun)
    foreach ($pkg in Get-XqPinnedPackages) {
        Write-Host "正在校验 $($pkg.Name)"
        $failure = "$($pkg.Name) 获取或校验失败，请检查 tools 目录、缓存和上游代理。"
        $source = Get-XqInstaller -Package $pkg -Proxy "socks5://$($main.Host):$($main.Port)"
        if ($pkg.Signed -and (Get-AuthenticodeSignature -LiteralPath $source).Status -ne 'Valid') {
            throw '数字签名无效。'
        }
        [IO.File]::Copy($source, (Join-Path $packages $pkg.Name))
    }

    $failure = '复制脚本失败，请检查仓库文件是否完整。'
    [IO.File]::Copy((Join-Path $PSScriptRoot '一键安装.cmd'), (Join-Path $stage '一键安装.cmd'))
    foreach ($name in 'setup.ps1', 'setup-admin.ps1', 'package.ps1') {
        [IO.File]::Copy((Join-Path $PSScriptRoot $name), (Join-Path $app $name))
    }
    foreach ($name in $script:XqWinTunFiles) {
        [IO.File]::Copy((Join-Path $scripts $name), (Join-Path $winTun $name))
    }

    Write-Host '正在加密配置并复核安装包。'
    $failure = '配置读取或加密失败，请检查文件权限，等 cache.db 写入完成后重试。'
    $privatePath = Join-Path $app 'xq-config.enc'
    $plain = New-XqConfigZip
    try { [IO.File]::WriteAllBytes($privatePath, (Protect-XqConfig -Bytes $plain -Password $Password)) }
    finally {
        [Array]::Clear($plain)
        $plain = $null
    }

    $failure = '安装包复核失败，请检查文件和磁盘后重新导出。'
    $manifest = New-XqPackageManifest -AppRoot $app
    $manifest | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $app 'manifest.json') -Encoding UTF8
    $null = Read-XqPackageManifest -AppRoot $app
    $check = Unprotect-XqConfig -Bytes (Read-XqFileBytes $privatePath) -Password $Password
    [Array]::Clear($check)

    $failure = '保存安装包失败，请换一个新的导出目录。'
    Move-XqDirectoryWithRetry -Source $stage -Destination $OutDir
} catch { throw "$failure 原因：$($_.Exception.Message)" }
finally {
    if ([IO.Directory]::Exists($stage)) { Remove-Item -LiteralPath $stage -Force -Recurse }
}
Write-Host "安装包已保存到 $OutDir" -ForegroundColor Green
Write-Host '请复制整个文件夹到另一台电脑，双击“一键安装.cmd”，输入密码。'
