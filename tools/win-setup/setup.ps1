#requires -Version 7.4
# 批处理入口用这些提示，未安装 PowerShell 时也能显示。
# [X] app\setup.ps1 缺失。请先导出安装包，再双击包内的“一键安装.cmd”。
# [X] AMD64 架构不符。请在 Windows 11 x64 电脑上运行。
# [X] UNC 路径和网络盘无法提权安装，请先把整个安装包复制到本地磁盘。
# [X] MSI 文件缺失或校验失败，请重新复制整个安装包。
# [X] PowerShell 7.4 或更高版本不可用，请检查安装结果后重试。
# 在目标电脑以当前用户运行。
param(
    [switch]$Check,
    [switch]$Yes,
    [securestring]$Password,
    [string]$DocumentsDir = [Environment]::GetFolderPath('MyDocuments')
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Set-StrictMode -Off

# Start-Transcript 也会记下捕获的异常，控制器的错误正文可能含节点名。
# 只把本脚本整理过的进度、结果和处理建议写入日志。
function Write-XqSetupMessage([string]$Message, [switch]$Warning) {
    if ($logging) {
        $line = if ($Warning) { "[警告] $Message" } else { $Message }
        Add-Content -LiteralPath $log -Value $line -Encoding UTF8 -ErrorAction SilentlyContinue
    }
    if ($Warning) { Write-Warning $Message } else { Write-Host $Message }
}

function Read-XqSetupArchive {
    $bytes = [IO.File]::ReadAllBytes((Join-Path $PSScriptRoot 'xq-config.enc'))
    for ($attempt = 1; $attempt -le 3; $attempt++) {
        $key = if ($Password) { $Password } else { Read-Host '输入安装包密码' -AsSecureString }
        try {
            $plain = Unprotect-XqConfig -Bytes $bytes -Password $key
            return [IO.Compression.ZipArchive]::new([IO.MemoryStream]::new($plain, $false), 'Read')
        } catch {
            if ($Password -or $attempt -eq 3) { throw }
            Write-Warning '密码错误或安装包损坏，请重试。'
        } finally {
            if (-not $Password -and $key) { $key.Dispose() }
        }
    }
}

function Read-XqEntryJson([string]$Name) {
    $reader = [IO.StreamReader]::new($archive.GetEntry($Name).Open())
    try { ConvertFrom-Json -InputObject $reader.ReadToEnd() -NoEnumerate }
    finally { $reader.Dispose() }
}

function Test-XqEntryContent($Entry, [string]$Path, [byte[]]$Bytes = $null) {
    if (-not [IO.File]::Exists($Path)) { return $false }
    $expectedLen = if ($null -ne $Bytes) { $Bytes.Length } else { $Entry.Length }
    if ([IO.FileInfo]::new($Path).Length -ne $expectedLen) { return $false }
    if ($null -ne $Bytes) {
        $hash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($Bytes))
    } else {
        $stream = $Entry.Open()
        try { $hash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($stream)) }
        finally { $stream.Dispose() }
    }
    return $hash -eq (Get-FileHash -LiteralPath $Path).Hash
}

function Test-XqVcRuntime {
    $vc = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64' -ErrorAction SilentlyContinue
    if ($vc.Installed -ne 1) { return $false }
    foreach ($name in 'ucrtbase.dll','msvcp140.dll','msvcp140_atomic_wait.dll','vcruntime140.dll','vcruntime140_1.dll') {
        $path = Join-Path $env:WINDIR "System32\$name"
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return $false }
        if ($name -ne 'ucrtbase.dll') {
            $version = ((Get-Item -LiteralPath $path).VersionInfo.FileVersion -split ' ')[0] -as [version]
            if (-not $version -or $version -lt [version]'14.44.35211.0') { return $false }
        }
    }
    return $true
}

function Test-XqClashInstallNeeded([string]$Installed, [string]$Packaged) {
    $current = ConvertFrom-XqClashVersion ($Installed -split '\+', 2)[0]
    if (-not $current) { return $true }
    $target = ConvertFrom-XqClashVersion ($Packaged -split '\+', 2)[0]
    if ($current.Number -ne $target.Number) { return $current.Number -lt $target.Number }
    if (-not $current.PreRelease) { return $false }
    if (-not $target.PreRelease) { return $true }

    # 逐段比较预发布标识。纯数字排在其他标识之前，相同前缀下较短的版本更早。
    $left = $current.PreRelease.Split('.')
    $right = $target.PreRelease.Split('.')
    for ($i = 0; $i -lt [Math]::Min($left.Count, $right.Count); $i++) {
        $leftNumeric = $left[$i] -match '^[0-9]+$'
        $rightNumeric = $right[$i] -match '^[0-9]+$'
        if ($leftNumeric -ne $rightNumeric) { return $leftNumeric }
        $order = if ($leftNumeric) { ([bigint]$left[$i]).CompareTo([bigint]$right[$i]) }
                 else { [StringComparer]::OrdinalIgnoreCase.Compare($left[$i], $right[$i]) }
        if ($order) { return $order -lt 0 }
    }
    return $left.Count -lt $right.Count
}

function Invoke-XqPrerequisites {
    $options = @{PackageDir=$packages; Stamp=$stamp}
    if ($needVc) { $options.Vc = $pins | Where-Object Name -eq 'VC_redist.x64.exe' }
    if ($needClash) { $options.Clash = $clashPackage }
    # 提权命令不带明文配置，只传递路径和预检时的摘要。
    $temp = Join-Path $logDir ([guid]::NewGuid().ToString('N') + '.tmp')
    try {
        if ($needConfig) {
            [IO.File]::WriteAllText($temp, $configJson)
            $options.ConfigSource = $temp
            $options.ConfigHash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($configJson)))
            $options.OriginalHash = $originalHash
        }
        $payload = @{Path=$admin; Options=$options} | ConvertTo-Json -Compress -Depth 5
        $encoded = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($payload))
        $command = @'
$p = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{0}')) | ConvertFrom-Json -AsHashtable
$bytes = [IO.File]::ReadAllBytes($p.Path)
if ([Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes)) -ne '{1}') {{
    throw 'setup-admin.ps1 已改变，请重新复制安装包。'
}}
$options = $p.Options
& ([scriptblock]::Create([Text.Encoding]::UTF8.GetString($bytes).TrimStart([char]0xFEFF))) @options
'@ -f $encoded, $adminHash
        Invoke-XqSetupAdmin -Command $command -FailureHint '，请重新运行安装。'
    } finally {
        Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue
    }
}

function Restore-XqClashData {
    $stage = Join-Path $env:APPDATA ('xq-clash-' + [guid]::NewGuid().ToString('N'))
    $backup = "$dataDir.bak-$stamp"
    try {
        $null = [IO.Directory]::CreateDirectory($stage)
        foreach ($entry in $dataEntries) {
            $path = Join-Path $stage $entry.FullName.Substring('clash-verge/'.Length)
            $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
            # 不沿用 ZIP 的旧时间，避免启动时被内置的地理数据库覆盖。
            [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $path)
            if ($path -match '\.(dat|mmdb)$') { [IO.File]::SetLastWriteTimeUtc($path, [datetime]::UtcNow) }
        }
        foreach ($name in 'clash-verge','verge-mihomo','verge-mihomo-alpha') {
            foreach ($process in (Get-XqSessionProcess -Name $name)) {
                Stop-Process -InputObject $process -Force
                if (-not $process.WaitForExit(5000)) { throw $hint }
            }
        }
        $existing = [IO.Directory]::Exists($dataDir)
        if ($existing) { Move-XqDirectoryWithRetry $dataDir $backup }
        try { Move-XqDirectoryWithRetry $stage $dataDir }
        catch {
            if ($existing -and -not [IO.Directory]::Exists($dataDir)) { Move-XqDirectoryWithRetry $backup $dataDir }
            throw
        }
    } finally {
        Remove-Item -LiteralPath $stage -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Test-XqPort([int]$Port) {
    $address = if ($Port -eq $mainPort) { $mainHost } else { '127.0.0.1' }
    $up = Test-XqSocks5Upstream -ProxyHost $address -ProxyPort $Port
    return $up.Socks5Tcp -and $up.UdpAssociate
}

function Find-XqController {
    try {
        $ctrl = Resolve-XqMihomoController -RoutesConfig $routes
        if ($ctrl -and (Invoke-XqMihomoApi -Method GET -Path '/proxies' -Controller $ctrl -TimeoutMs 1500).proxies) {
            return $ctrl
        }
    } catch { }
}

function Start-XqClash {
    $ctrl = Find-XqController
    # 已有实例启动较慢时，桌面启动请求可能没有创建新进程。
    if (-not $ctrl -and -not (Start-XqDesktopProcess -FilePath $clash.Path -TimeoutMs 30000) -and
        -not (Get-XqSessionProcess -Name 'clash-verge')) { throw $hint }
    $deadline = [Environment]::TickCount64 + 90000
    do {
        if (-not $ctrl) { $ctrl = Find-XqController }
        if ($ctrl -and (Test-XqPort $mainPort)) { return $ctrl }
        $ctrl = $null
        Start-Sleep -Milliseconds 500
    } while ([Environment]::TickCount64 -lt $deadline)
    throw $hint
}

function Restore-XqSelections {
    $pending = [Collections.Generic.List[string]]::new()
    foreach ($prop in $selections.PSObject.Properties) { $pending.Add($prop.Name) }
    $deadline = [Environment]::TickCount64 + 20000
    while ($pending.Count -and [Environment]::TickCount64 -lt $deadline) {
        try {
            $timeout = [Math]::Clamp(($deadline - [Environment]::TickCount64), 1L, 3000L)
            $groups = (Invoke-XqMihomoApi -Method GET -Path '/proxies' -Controller $controller -TimeoutMs $timeout).proxies
            foreach ($name in $pending.ToArray()) {
                if ([Environment]::TickCount64 -ge $deadline) { break }
                $group = $groups.PSObject.Properties[$name].Value
                if ($group.type -ne 'Selector') { continue }
                $node = $selections.PSObject.Properties[$name].Value
                if ($group.now -ceq $node -or (-not $needData -and $group.now -notin 'REJECT','REJECT-DROP','COMPATIBLE')) {
                    [void]$pending.Remove($name)
                } elseif ($node -cin $group.all) {
                    $path = '/proxies/' + [Uri]::EscapeDataString($name)
                    try {
                        # 下次读取时再确认是否生效。
                        $timeout = [Math]::Clamp(($deadline - [Environment]::TickCount64), 1L, 3000L)
                        $null = Invoke-XqMihomoApi -Method PUT -Path $path -BodyObject @{name=$node} -Controller $controller -TimeoutMs $timeout
                    } catch { }
                }
            }
        } catch { }
        if ($pending.Count) { Start-Sleep -Milliseconds 500 }
    }
    foreach ($name in $pending) {
        $label = $name -replace '[\p{Cc}\p{Cf}]',''
        Write-XqSetupMessage "策略组「$label」未恢复，请在 Clash Verge 中手动选择。" -Warning
    }
    return $pending.Count
}

function Restore-XqUserFile($File) {
    $path = $File.Path
    $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path))
    $temp = "$path.$([guid]::NewGuid().ToString('N')).tmp"
    try {
        if ($null -ne $File.Bytes) { [IO.File]::WriteAllBytes($temp, $File.Bytes) }
        else { [IO.Compression.ZipFileExtensions]::ExtractToFile($File.Entry, $temp) }
        if ($File.Exists) { [IO.File]::Replace($temp, $path, "$path.bak-$stamp") }
        else { [IO.File]::Move($temp, $path) }
    } finally {
        Remove-Item -LiteralPath $temp -Force -ErrorAction SilentlyContinue
    }
}

function Install-XqWinTunOffline {
    # 即使缓存刚被移走或改写，也不允许原安装器回退到下载。
    function Invoke-WebRequest { throw '安装文件缺失或损坏，请重新复制安装包。' }
    & (Join-Path $tunDir 'install.ps1') -StopProxifier -StartService -CacheDir $packages 3>&1 6>&1 |
        ForEach-Object { Write-XqSetupMessage "$_" -Warning:($_ -is [Management.Automation.WarningRecord]) }
}

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
$logDir = Join-Path $env:LOCALAPPDATA 'xq-setup'
$log = Join-Path $logDir "setup-$stamp.log"
$logging = $false
$archive = $null
$hint = '请先把整个安装包复制到本地磁盘。'
try {
    if ($PSScriptRoot.StartsWith('\\') -or [IO.DriveInfo]::new([IO.Path]::GetPathRoot($PSScriptRoot)).DriveType -eq 'Network') {
        throw $hint
    }
    $hint = '安装包文件缺失或校验失败，请重新复制整个安装包。'
    $DocumentsDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DocumentsDir)
    . (Join-Path $PSScriptRoot 'package.ps1')
    $admin = Join-Path $PSScriptRoot 'setup-admin.ps1'
    $manifest = Read-XqPackageManifest -AppRoot $PSScriptRoot
    $adminHash = $manifest.Files['setup-admin.ps1'].sha256
    $clashPackage = $manifest.Clash
    $tunDir = Join-Path $PSScriptRoot 'xq-wintun'
    $packages = Join-Path $PSScriptRoot 'packages'
    $pins = Get-XqPinnedPackages
    . (Join-Path $tunDir 'xq_wintun.ps1')
    . (Join-Path $tunDir 'setup-elevation.ps1')

    $hint = '密码错误或安装包损坏，请核对密码或重新复制安装包。'
    $archive = Read-XqSetupArchive
    $hint = '包内配置无效，请在原电脑重新导出。'
    $config = Convert-XqConfigForUser -Config (Read-XqEntryJson 'app-config.json')
    $configJson = ConvertTo-Json -InputObject $config -Depth 100
    $mainHost, $mainPort = $config.proxies[0].socks5ProxyEndpoint -split ':'
    $mainPort = [int]$mainPort
    $selections = Read-XqEntryJson 'selections.json'
    $routesEntry = $archive.GetEntry('routes.json')
    $routeBytes = $null
    if ($routesEntry) {
        $routeStream = $routesEntry.Open()
        try {
            $routeMem = [IO.MemoryStream]::new()
            try { $routeStream.CopyTo($routeMem); $routeBytes = Convert-XqRoutesBytes -Bytes $routeMem.ToArray() -Expand }
            finally { $routeMem.Dispose() }
        } finally { $routeStream.Dispose() }
        $routes = Get-XqRoutesConfig -RoutesJson ([Text.Encoding]::UTF8.GetString($routeBytes))
    } else {
        $routes = Get-XqDefaultRoutesConfig
    }
    $hasManagedSlots = Test-XqHasManagedRouteSlots $config
    if ($hasManagedSlots -and -not $routesEntry) { throw $hint }
    $useRouteSlots = $hasManagedSlots
    $slotPorts = @(if ($useRouteSlots) { $routes.routes | Where-Object mode -ne 'direct' | ForEach-Object { [int]$_.port } })
    $ports = @(@($mainPort) + $slotPorts | Sort-Object -Unique)
    $localPorts = @(@(if ($mainHost -in '127.0.0.1', 'localhost', '::1') { $mainPort }) + $slotPorts | Sort-Object -Unique)
    $dataEntries = @($archive.Entries | Where-Object { $_.FullName.StartsWith('clash-verge/') -and $_.Name })
    foreach ($entry in $dataEntries) {
        if ($entry.FullName -match '[:\\]|//|/(?:\.+|[^/]*[. ])(?:/|$)') { throw $hint }
    }
    foreach ($name in 'verge.yaml','config.yaml','profiles.yaml') {
        if (-not $archive.GetEntry("clash-verge/$name")) { throw $hint }
    }

    foreach ($pin in $pins) {
        if (-not $pin.Signed) { continue }
        $hint = "$($pin.Name) 数字签名校验失败，请连接网络（无需代理），让 Windows 获取根证书后重新运行安装。"
        $signature = Get-AuthenticodeSignature -LiteralPath (Join-Path $packages $pin.Name)
        if ($signature.Status -ne 'Valid') { throw $hint }
    }
    $hint = '请检查系统策略、运行库、端口占用和当前用户的文件权限。'
    try { Assert-XqSameDesktopUser }
    catch { $hint = $_.Exception.Message; throw $hint }
    $policy = Get-ItemProperty -LiteralPath 'HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy' -ErrorAction SilentlyContinue
    if ($policy.VerifiedAndReputablePolicyState -eq 1) {
        $hint = '智能应用控制 (Smart App Control) 已开启，会阻止未签名的启动壳和托盘。请先处理系统策略。'
        throw $hint
    }
    if ($policy.VerifiedAndReputablePolicyState -eq 2) { Write-Warning '智能应用控制 (Smart App Control) 正在评估，可能阻止未签名程序。' }
    if (Get-Process -Name 'xq-tun-run*' -ErrorAction SilentlyContinue | Where-Object ProcessName -Match '^xq-tun-run(-\d+)?$') {
        $hint = '请先关闭所有会话中的 [TUN] 终端，再重新安装。'
        throw $hint
    }
    $currentSession = [Diagnostics.Process]::GetCurrentProcess().SessionId
    foreach ($listener in (Get-NetTCPConnection -State Listen | Where-Object LocalPort -In $localPorts)) {
        $proc = Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue
        $program = $proc.ProcessName
        if ($program -notin 'verge-mihomo','verge-mihomo-alpha') {
            $hint = "端口 $($listener.LocalPort) 被 $program (PID $($listener.OwningProcess)) 占用，请先释放端口。"
            throw $hint
        }
        if ($null -ne $proc.SessionId -and $proc.SessionId -ne $currentSession) {
            $hint = "端口 $($listener.LocalPort) 由服务模式或其他会话的 $program (PID $($listener.OwningProcess)) 占用，请先关闭服务模式或退出后台内核。"
            throw $hint
        }
    }

    $needVc = -not (Test-XqVcRuntime)
    $clash = Get-XqClashInstall
    $needClash = Test-XqClashInstallNeeded $clash.Version $clashPackage.Version
    $dataDir = Join-Path $env:APPDATA 'io.github.clash-verge-rev.clash-verge-rev'
    # 只比较 profiles。运行时改写的 YAML、数据库和备份不参与判断。
    $profileEntries = @($dataEntries | Where-Object FullName -Like 'clash-verge/profiles/*')
    $profilesDir = Join-Path $dataDir 'profiles'
    $localProfiles = if ([IO.Directory]::Exists($profilesDir)) {
        Get-ChildItem -LiteralPath $profilesDir -Recurse -File -Force |
            Where-Object { [IO.Path]::GetRelativePath($profilesDir, $_.FullName) -notlike '*.bak*' }
    }
    $needData = -not [IO.Directory]::Exists($dataDir) -or @($localProfiles).Count -ne $profileEntries.Count
    if (-not $needData) {
        foreach ($reqName in 'verge.yaml', 'config.yaml', 'profiles.yaml') {
            if (-not [IO.File]::Exists((Join-Path $dataDir $reqName))) { $needData = $true; break }
        }
    }
    if (-not $needData) {
        foreach ($provEntry in @($dataEntries | Where-Object FullName -Like 'clash-verge/providers/*')) {
            if (-not [IO.File]::Exists((Join-Path $dataDir $provEntry.FullName.Substring('clash-verge/'.Length)))) {
                $needData = $true
                break
            }
        }
    }
    foreach ($entry in $profileEntries) {
        if ($needData -or -not (Test-XqEntryContent $entry (Join-Path $dataDir $entry.FullName.Substring('clash-verge/'.Length)))) {
            $needData = $true
            break
        }
    }
    $configPath = Join-Path $env:ProgramFiles 'ProxiFyre\app-config.json'
    $originalHash = 'Missing'
    $needConfig = $true
    if ([IO.File]::Exists($configPath)) {
        $originalHash = (Get-FileHash -LiteralPath $configPath).Hash
        try {
            $current = [Text.Json.Nodes.JsonNode]::Parse([IO.File]::ReadAllText($configPath))
            $needConfig = -not [Text.Json.Nodes.JsonNode]::DeepEquals($current, [Text.Json.Nodes.JsonNode]::Parse($configJson))
        } catch [Text.Json.JsonException] { }
    }
    $replaced = [Collections.Generic.List[string]]::new()
    if ($needData -and [IO.Directory]::Exists($dataDir)) { $replaced.Add($dataDir) }
    if ($needConfig -and $originalHash -ne 'Missing') { $replaced.Add($configPath) }
    $installedControl = Join-Path $env:LOCALAPPDATA 'xq-wintun\xq_wintun.ps1'
    if ([IO.File]::Exists($installedControl) -and
        (Get-FileHash -LiteralPath $installedControl).Hash -ne $manifest.Files['xq-wintun/xq_wintun.ps1'].sha256) {
        $replaced.Add($installedControl)
    }
    $targets = [ordered]@{
        'routes.json' = Get-XqRoutesFilePath
        'ui-settings.json' = Join-Path $env:LOCALAPPDATA 'ProxiFyreUI\ui-settings.json'
        'Microsoft.PowerShell_profile.ps1' = Join-Path $DocumentsDir 'PowerShell\Microsoft.PowerShell_profile.ps1'
        'xq_common.ps1' = Join-Path $DocumentsDir 'PowerShell\xq_common.ps1'
    }
    $files = foreach ($name in $targets.Keys) {
        $entry = $archive.GetEntry($name)
        $path = $targets[$name]
        $overrideBytes = if ($name -eq 'routes.json') { $routeBytes } else { $null }
        if ($entry -and -not (Test-XqEntryContent $entry $path $overrideBytes)) {
            $exists = [IO.File]::Exists($path)
            if ($exists) { $replaced.Add($path) }
            [pscustomobject]@{Entry=$entry; Path=$path; Exists=$exists; Bytes=$overrideBytes}
        }
    }

    $plan = @(
        '安装计划'
        if ($needVc) { '  安装 VC++ x64 运行库' }
        if ($needClash) { "  安装 Clash Verge $($clashPackage.Version)" }
        else { "  保留 Clash Verge $($clash.Version)" }
        if ($needData) { '  还原 Clash Verge 数据目录' }
        if ($needConfig) { '  写入 ProxiFyre 配置' }
        foreach ($file in $files) { "  还原 $($file.Path)" }
        '  启动 Clash Verge、检查策略组、停用 Proxifier、安装 WIN TUN 并启动服务和托盘'
        foreach ($path in $replaced) { "  将备份并替换 $path" }
    )
    foreach ($line in $plan) { Write-Host $line }
    if ($Check) { Write-Host '只读检查完成。'; exit 0 }
    if ($replaced.Count -and -not $Yes -and (Read-Host '确认备份后替换以上文件或目录？[y/N]') -notin 'y','yes') {
        Write-Host '已取消安装。'
        exit 0
    }

    $hint = '无法创建安装日志，请检查当前用户的本地目录权限。'
    $null = [IO.Directory]::CreateDirectory($logDir)
    [IO.File]::WriteAllLines($log, [string[]]$plan)
    $logging = $true
    Unblock-File -LiteralPath (Join-Path (Split-Path -Parent $PSScriptRoot) '一键安装.cmd') -ErrorAction SilentlyContinue
    Get-ChildItem -LiteralPath $PSScriptRoot -Recurse -File -Force | ForEach-Object {
        Unblock-File -LiteralPath $_.FullName -ErrorAction SilentlyContinue
    }
    if ($needVc -or $needClash -or $needConfig) {
        Write-XqSetupMessage '正在安装依赖并配置 ProxiFyre，请确认管理员权限。'
        $hint = '提权安装失败，请确认管理员权限后重试。'
        Invoke-XqPrerequisites
        $clash = Get-XqClashInstall
    }
    if ($needData) {
        Write-XqSetupMessage '正在还原 Clash Verge 数据。'
        $hint = '还原数据失败，请从托盘图标退出 Clash Verge，然后重新运行安装。'
        Restore-XqClashData
    }
    $hint = "Clash Verge 启动失败或控制器、SOCKS5 端口 $mainPort 未就绪。请手动启动 Clash Verge 并检查配置后重试。"
    Write-XqSetupMessage '正在等待 Clash Verge 和 SOCKS5 就绪。'
    $controller = Start-XqClash
    $unresolved = Restore-XqSelections
    foreach ($file in $files) {
        $hint = "还原 $($file.Entry.Name) 失败，请检查文件权限后重试。"
        Restore-XqUserFile $file
    }
    $hint = 'WIN TUN 安装失败，请检查驱动和管理员权限。若运行库尚未更新，请重启电脑后重新运行安装。'
    Write-XqSetupMessage '正在安装 WIN TUN，请确认管理员权限。'
    Install-XqWinTunOffline
    if ($useRouteSlots) {
        $hint = '同步 WIN TUN 路由失败，请检查服务和配置后重试。'
        Write-XqSetupMessage '正在同步 WIN TUN 路由。'
        Sync-XqProxiFyreRoutes 3>&1 6>&1 |
            ForEach-Object { Write-XqSetupMessage "$_" -Warning:($_ -is [Management.Automation.WarningRecord]) }
    }

    $hint = 'WIN TUN 本地检查未通过，请检查端口、服务和托盘后重试。'
    $result = [ordered]@{'Clash Verge'=$clash.Version}
    $healthy = $true
    foreach ($port in $ports) {
        if (Test-XqPort $port) { $result["SOCKS5 $port"] = '正常' }
        else { $result["SOCKS5 $port"] = '未响应'; $healthy = $false }
    }
    $result['策略组'] = if ($unresolved) { "$unresolved 个待手动选择" } else { '正常' }
    $result['ProxiFyreService'] = (Get-Service -Name ProxiFyreService -ErrorAction SilentlyContinue).Status
    $tray = Get-XqSessionProcess -Name 'xq-tun-tray'
    $result['托盘'] = if ($tray) { '运行中' } else { '未启动' }
    $expectedCopies = if ($useRouteSlots) { $routes.routes.Count } else { 0 }
    $copies = if ($useRouteSlots) {
        @($routes.routes | Where-Object { [IO.File]::Exists((Get-XqRouteLauncherPath -Port $_.port)) }).Count
    } else { 0 }
    if ($useRouteSlots) { $result['启动壳副本'] = "$copies / $expectedCopies" }
    Write-XqSetupMessage ($result.GetEnumerator() | Format-Table -HideTableHeaders | Out-String)
    if (-not $healthy -or -not $tray -or $result['ProxiFyreService'] -ne 'Running' -or $copies -ne $expectedCopies) {
        throw $hint
    }
    try {
        $line = xq_wintun status -Verify 6>&1 | Where-Object { "$_" -match '^\s*端到端保护自检\s*[:：]' }
        if ($line) { Write-XqSetupMessage "$line" }
        if ("$line" -notmatch '^\s*端到端保护自检\s*[:：]\s*PASS\b') { throw '联网验证未通过' }
    } catch { Write-XqSetupMessage '未能确认公网出口，联网后请运行 xq_wintun status -Verify。' -Warning }
    Write-XqSetupMessage '安装完成。重启后不会自动启动，请先打开 Clash Verge，再运行 xq_wintun on。'
    if ($useRouteSlots -and ($routes.routes | Where-Object mode -eq 'direct')) {
        Write-XqSetupMessage 'direct 路由（默认 v2rayn，端口 16880）需要另装对应程序，安装包未包含。'
    }
    exit 0
} catch {
    $reason = $_.Exception.Message
    Write-XqSetupMessage "[失败] $hint"
    if ($reason -and -not $hint.Contains($reason)) { Write-XqSetupMessage "原因：$reason" }
    if ($logging) { Write-Host "日志在 $log" }
    exit 1
} finally {
    if ($archive) { $archive.Dispose() }
    if ($logging) {
        foreach ($path in $replaced) {
            $backup = if ($path -eq $installedControl) { "$path.bak" } else { "$path.bak-$stamp" }
            if (Test-Path -LiteralPath $backup) { Write-XqSetupMessage "备份在 $backup" }
        }
    }
}
