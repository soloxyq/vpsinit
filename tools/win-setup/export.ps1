#requires -Version 7.4
param(
    [string]$OutDir = (Join-Path ([Environment]::GetFolderPath('DesktopDirectory')) ('XQ一键安装包-' + (Get-Date -Format 'yyyyMMdd-HHmm'))),
    [securestring]$Password,
    [string]$CacheDir = (Join-Path ([IO.Path]::GetTempPath()) 'xq-wintun-pkgs'),
    [string]$DocumentsDir = [Environment]::GetFolderPath('MyDocuments')
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Set-StrictMode -Off
trap {
    $message = $_.Exception.Message -replace '[\r\n]+', ' '
    Write-Host "[失败] $message" -ForegroundColor Red
    exit 1
}
. (Join-Path $PSScriptRoot 'package.ps1')
$tools = Split-Path -Parent $PSScriptRoot
$scripts = Join-Path (Split-Path -Parent $tools) 'WIKI\WIN_PROXIFYRE\scripts'
. (Join-Path $scripts 'xq_wintun.ps1')

function Get-XqDownloadError($Exception, [string]$Item) {
    $status = [int]$Exception.Response.StatusCode
    if ($status -eq 404) { return "找不到$Item（HTTP 404）。" }
    if ($status -in 403,429) { return "请求次数受限（HTTP $status），请稍后重试。" }
    return "无法获取$Item，请检查网络和上游代理。"
}

function Save-XqInstaller {
    param($Package, [string]$Url, [string]$Proxy)
    $null = [IO.Directory]::CreateDirectory($CacheDir)
    $path = Join-Path $CacheDir $Package.Name
    $tmp = Join-Path $CacheDir ([guid]::NewGuid().ToString('N') + '-' + $Package.Name)
    try {
        try { Invoke-WebRequest -Uri $Url -OutFile $tmp -Proxy $Proxy -TimeoutSec 120 }
        catch { throw (Get-XqDownloadError $_.Exception "安装程序 $($Package.Name)") }
        if ((Get-Item -LiteralPath $tmp).Length -ne $Package.Bytes) { throw '下载的文件大小不符。' }
        if ((Get-FileHash -LiteralPath $tmp -Algorithm SHA256).Hash -ne $Package.Sha256) { throw '下载的文件 SHA-256 不符。' }
        [IO.File]::Move($tmp, $path, $true)
    } finally { [IO.File]::Delete($tmp) }
    return $path
}

function Get-XqInstaller {
    param($Package, [string]$Proxy)
    foreach ($dir in $tools, $CacheDir) {
        $path = Join-Path $dir $Package.Name
        if ([IO.File]::Exists($path) -and (Get-Item -LiteralPath $path).Length -eq $Package.Bytes -and
            (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -eq $Package.Sha256) { return $path }
    }
    Save-XqInstaller $Package $Package.Url $Proxy
}

function Get-XqClashInstaller([string]$Version, [string]$Proxy) {
    $name = "Clash.Verge_$($Version)_x64-setup.exe"
    $package = [ordered]@{ name=$name; version=$Version }
    Write-Host "正在查找 $name"
    foreach ($dir in $tools, $CacheDir) {
        $path = Join-Path $dir $name
        if (-not [IO.File]::Exists($path)) { continue }
        # 本地副本直接使用，记录本次打包的大小和摘要。
        $package.bytes = (Get-Item -LiteralPath $path).Length
        if (-not $package.bytes) {
            if ($dir -eq $tools) { throw "$path 是空文件，请替换后重新导出。" }
            continue
        }
        $package.sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()
        return @{ Path=$path; Package=$package }
    }

    $repo = 'clash-verge-rev/clash-verge-rev'
    $releases = "https://github.com/$repo/releases"
    $hint = "也可以从 GitHub 发布页 $releases/tag/v$Version 下载 $name，放到仓库的 tools 目录后重新导出。"
    try {
        $release = Invoke-RestMethod -Method Get -Uri "https://api.github.com/repos/$repo/releases/tags/v$Version" -Headers @{
            Accept = 'application/vnd.github+json'
        } -Proxy $Proxy -TimeoutSec 30
    } catch {
        $reason = Get-XqDownloadError $_.Exception "GitHub 发布版本 v$Version"
        throw "$reason$hint"
    }
    $asset = $release.assets | Where-Object name -CEQ $name
    if (-not $asset) { throw "GitHub 发布页找不到安装程序 $name。$hint" }
    if ($asset.digest -isnot [string] -or $asset.digest -cnotmatch '^sha256:([0-9a-fA-F]{64})\z') {
        throw "GitHub 未公布有效的 SHA-256 摘要。$hint"
    }
    $package.sha256 = $Matches[1].ToLowerInvariant()
    if (($asset.size -isnot [long] -and $asset.size -isnot [int]) -or $asset.size -le 0) {
        throw "GitHub 公布的文件大小无效。$hint"
    }
    $package.bytes = $asset.size
    Write-Host "正在下载并校验 $name"
    try { $path = Save-XqInstaller $package "$releases/download/v$Version/$name" $Proxy }
    catch { throw "$($_.Exception.Message)$hint" }
    return @{ Path=$path; Package=$package }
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

# 旧的 $PROFILE 不会加载 xq_local.ps1。导出时补上，否则目标电脑还原后会丢掉自己的命令。
function Add-XqLocalLoader([byte[]]$Bytes) {
    $reader = [IO.StreamReader]::new([IO.MemoryStream]::new($Bytes), [Text.UTF8Encoding]::new($false), $true)
    $text = $reader.ReadToEnd()
    # 只认启动时执行的点源语句，注释、提示文字和函数体里的不算。
    $isLoader = { $args[0] -is [Management.Automation.Language.CommandAst] -and $args[0].InvocationOperator -eq 'Dot' -and
        $args[0].CommandElements[0].Extent.Text -like '*xq_local.ps1*' }
    if ([Management.Automation.Language.Parser]::ParseInput($text, [ref]$null, [ref]$null).Find($isLoader, $false)) { return ,$Bytes }
    $loader = "`n`n# 加载只属于这台电脑的命令`nif (Test-Path -LiteralPath `"`$PSScriptRoot\xq_local.ps1`") { . `"`$PSScriptRoot\xq_local.ps1`" }`n"
    # 末尾是数字签名或 begin/process/end 块时不能再追加语句，否则整个 $PROFILE 都无法加载。
    $errors = $null
    $null = [Management.Automation.Language.Parser]::ParseInput($text + $loader, [ref]$null, [ref]$errors)
    if ($errors) {
        Write-Warning '无法在 $PROFILE 末尾加上 xq_local.ps1 的加载语句，已原样导出。另一台电脑安装后需要手动加上。'
        return ,$Bytes
    }
    return ,[byte[]]($Bytes + $reader.CurrentEncoding.GetBytes($loader))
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
            if ($null -ne $routeBytes) {
                Add-XqZipFile 'routes.json' (Convert-XqRoutesBytes -Bytes $routeBytes)
            }
            $json = ConvertTo-Json -InputObject $selections -Compress
            Add-XqZipFile 'selections.json' ([Text.Encoding]::UTF8.GetBytes($json))
            $optional = @(
                (Join-Path $env:LOCALAPPDATA 'ProxiFyreUI\ui-settings.json')
                (Join-Path $DocumentsDir 'PowerShell\Microsoft.PowerShell_profile.ps1')
                (Join-Path $DocumentsDir 'PowerShell\xq_common.ps1')
            )
            foreach ($path in $optional) {
                if ([IO.File]::Exists($path)) {
                    $name = [IO.Path]::GetFileName($path)
                    $bytes = Read-XqFileBytes $path
                    if ($name -eq 'Microsoft.PowerShell_profile.ps1') { $bytes = Add-XqLocalLoader $bytes }
                    Add-XqZipFile $name $bytes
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

$clash = Get-XqClashInstall
if (-not $clash) { throw '未找到已安装的 Clash Verge，请先安装或修复后重新导出。' }
if (-not (ConvertFrom-XqClashVersion $clash.Version)) {
    $displayVersion = [string]$clash.Version -replace '[\p{Cc}\p{Cf}]',''
    throw "Clash Verge 注册表中的版本号（DisplayVersion）无效：$displayVersion。请检查安装后重新导出。"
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
    if ([IO.File]::Exists($routesPath)) {
        $routeBytes = Read-XqFileBytes $routesPath
        $routes = Get-XqRoutesConfig -RoutesPath $routesPath
        if (-not [Linq.Enumerable]::SequenceEqual($routeBytes, (Read-XqFileBytes $routesPath))) {
            throw '配置已改变。'
        }
    } elseif (Test-XqHasManagedRouteSlots $config) {
        throw 'app-config.json 含有多路路由槽位但缺少 routes.json，请先运行 xq_wintun route sync-pf。'
    } else {
        $routeBytes = $null
        $routes = Get-XqDefaultRoutesConfig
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

$proxy = "socks5://$($main.Host):$($main.Port)"
$installer = Get-XqClashInstaller -Version $clash.Version -Proxy $proxy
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
    $failure = "复制 $($installer.Package.Name) 失败，请检查安装程序和剩余空间。"
    [IO.File]::Copy($installer.Path, (Join-Path $packages $installer.Package.Name))
    foreach ($pkg in Get-XqPinnedPackages) {
        Write-Host "正在校验 $($pkg.Name)"
        $failure = "$($pkg.Name) 获取或校验失败，请检查 tools 目录、缓存和上游代理。"
        $source = Get-XqInstaller -Package $pkg -Proxy $proxy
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
    $manifest = New-XqPackageManifest -AppRoot $app -Clash $installer.Package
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
