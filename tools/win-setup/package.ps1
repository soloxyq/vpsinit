#requires -Version 7.4
# Clash Verge 跟随导出电脑上的版本，其余安装程序固定版本。
$script:XqPinnedPackages = @(
    [ordered]@{ Name='PowerShell-7.6.11-win-x64.msi'; Bytes=118083584L; Sha256='630c66f5d33cc658b30a3d1df597da9a02324a8704f4a912d20a99a09ab9db87'; Signed=$true; Url='https://github.com/PowerShell/PowerShell/releases/download/v7.6.11/PowerShell-7.6.11-win-x64.msi' },
    [ordered]@{ Name='VC_redist.x64.exe'; Bytes=18863152L; Sha256='7aca0477c32519e54d888102ecf02495c8c05f83d61858a73bf75958ddc29835'; Signed=$true; Url='https://download.visualstudio.microsoft.com/download/pr/c5d455ba-0384-409f-a5c4-c8faba4b0205/7ACA0477C32519E54D888102ECF02495C8C05F83D61858A73BF75958DDC29835/VC_redist.x64.exe' },
    [ordered]@{ Name='Windows.Packet.Filter.3.6.2.1.x64.msi'; Bytes=819200L; Sha256='9c388c0b7f189f7fa98720bae2caecf7d64f30910838b80b438ecf8956b8502c'; Signed=$true; Url='https://github.com/wiresock/ndisapi/releases/download/v3.6.2/Windows.Packet.Filter.3.6.2.1.x64.msi' },
    [ordered]@{ Name='ProxiFyre-2.10.0-win-x64.msi'; Bytes=1937408L; Sha256='8e161a37c492cdaf6ccdacc41f7fe1f818a3e3037f65c39d1842a792cd6e7a31'; Signed=$false; Url='https://github.com/wiresock/proxifyre/releases/download/v2.10.0/ProxiFyre-2.10.0-win-x64.msi' }
)
$script:XqWinTunFiles = @(
    'install.ps1', 'install-admin.ps1', 'setup-elevation.ps1', 'xq_wintun.ps1',
    'xq-tun-run.cs', 'xq-tun-tray.cs', 'uninstall.ps1', 'verify.ps1'
)

function Get-XqPinnedPackages {
    foreach ($pkg in $script:XqPinnedPackages) { [pscustomobject]$pkg }
}

function Get-XqClashInstall {
    Set-StrictMode -Off
    $entry = Get-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Clash Verge' -ErrorAction SilentlyContinue
    if (-not $entry.InstallLocation) { return }
    $path = Join-Path $entry.InstallLocation.Trim('"') 'clash-verge.exe'
    if (-not [IO.File]::Exists($path)) { return }
    [pscustomobject]@{ Version=$entry.DisplayVersion; Path=$path }
}

function ConvertFrom-XqClashVersion($Version) {
    Set-StrictMode -Off
    if ($Version -isnot [string] -or
        $Version -cnotmatch '^(?<number>[0-9]+\.[0-9]+\.[0-9]+)(?:-(?<pre>[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?\z') {
        return
    }
    $number = $Matches.number -as [version]
    if ($number) { [pscustomobject]@{ Number=$number; PreRelease=$Matches.pre } }
}

function Read-XqFileBytes {
    param([string]$Path)
    $file = [IO.File]::Open($Path, 'Open', 'Read', 'ReadWrite, Delete')
    try {
        $bytes = [byte[]]::new($file.Length)
        $file.ReadExactly($bytes, 0, $bytes.Length)
        return ,$bytes
    } finally { $file.Dispose() }
}

function ConvertTo-XqPasswordBytes {
    param([securestring]$Password)
    $chars = [char[]]::new($Password.Length)
    $ptr = [Runtime.InteropServices.Marshal]::SecureStringToGlobalAllocUnicode($Password)
    try {
        [Runtime.InteropServices.Marshal]::Copy($ptr, $chars, 0, $chars.Length)
        return ,([Text.Encoding]::UTF8.GetBytes($chars))
    } finally {
        [Array]::Clear($chars)
        [Runtime.InteropServices.Marshal]::ZeroFreeGlobalAllocUnicode($ptr)
    }
}

function Get-XqConfigKey {
    param([securestring]$Password, [byte[]]$Salt)
    $buffer = ConvertTo-XqPasswordBytes $Password
    try {
        return ,([Security.Cryptography.Rfc2898DeriveBytes]::Pbkdf2(
            $buffer, $Salt, 600000, [Security.Cryptography.HashAlgorithmName]::SHA256, 32))
    } finally { [Array]::Clear($buffer) }
}

# 依次存放版本头、盐、随机数、认证标签和密文。版本头也参与认证。
$script:XqMagic = [Text.Encoding]::ASCII.GetBytes('XQGCM1')
function Protect-XqConfig {
    param([byte[]]$Bytes, [securestring]$Password)
    if ($Password.Length -lt 8) { throw '密码至少需要 8 个字符。' }
    $salt = [Security.Cryptography.RandomNumberGenerator]::GetBytes(16)
    $nonce = [Security.Cryptography.RandomNumberGenerator]::GetBytes(12)
    $tag = [byte[]]::new(16)
    $cipher = [byte[]]::new($Bytes.Length)
    $key = Get-XqConfigKey $Password $salt
    try {
        $aes = [Security.Cryptography.AesGcm]::new($key, 16)
        try { $aes.Encrypt($nonce, $Bytes, $cipher, $tag, $script:XqMagic) }
        finally { $aes.Dispose() }
    } finally { [Array]::Clear($key) }

    $result = [byte[]]::new(50 + $cipher.Length)
    $script:XqMagic.CopyTo($result, 0)
    $salt.CopyTo($result, 6)
    $nonce.CopyTo($result, 22)
    $tag.CopyTo($result, 34)
    $cipher.CopyTo($result, 50)
    return ,$result
}

function Unprotect-XqConfig {
    param([byte[]]$Bytes, [securestring]$Password)
    try {
        if ($Bytes.Length -lt 50 -or
            -not [Linq.Enumerable]::SequenceEqual([byte[]]$Bytes[0..5], $script:XqMagic)) {
            throw '文件格式错误。'
        }
        $salt = [byte[]]$Bytes[6..21]
        $nonce = [byte[]]$Bytes[22..33]
        $tag = [byte[]]$Bytes[34..49]
        $cipher = [byte[]]::new($Bytes.Length - 50)
        [Array]::Copy($Bytes, 50, $cipher, 0, $cipher.Length)
        $plain = [byte[]]::new($cipher.Length)
        $key = Get-XqConfigKey $Password $salt
        try {
            $aes = [Security.Cryptography.AesGcm]::new($key, 16)
            try { $aes.Decrypt($nonce, $cipher, $tag, $plain, $script:XqMagic) }
            finally { $aes.Dispose() }
        } finally { [Array]::Clear($key) }
        return ,$plain
    } catch { throw '密码错误或加密文件已损坏，请检查密码或重新复制安装包。' }
}

# 只改路径前缀，在目录边界匹配（同时兼容反斜杠与正斜杠）。其他字段即使含有相同的文字也要保留。
function Convert-XqPathPrefix {
    param([string]$Value, [switch]$Expand)
    Set-StrictMode -Off
    if ([string]::IsNullOrEmpty($Value)) { return $Value }
    $roots = @(
        [pscustomobject]@{ Token='%LOCALAPPDATA%'; Path=$env:LOCALAPPDATA }
        [pscustomobject]@{ Token='%APPDATA%'; Path=$env:APPDATA }
        [pscustomobject]@{ Token='%USERPROFILE%'; Path=$env:USERPROFILE }
    ) | Sort-Object { $_.Path.Length } -Descending
    $normValue = $Value.Replace('/', '\')
    foreach ($root in $roots) {
        if ([string]::IsNullOrEmpty($root.Path)) { continue }
        $prefix = $root.Path.Replace('/', '\').TrimEnd('\')
        $replace = $root.Token
        if ($Expand) { $prefix, $replace = $replace, $root.Path.TrimEnd('\','/') }
        if ($normValue.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -and
            ($normValue.Length -eq $prefix.Length -or $normValue[$prefix.Length] -eq '\')) {
            return $replace + $Value.Substring($prefix.Length)
        }
    }
    return $Value
}

function Convert-XqConfigPaths {
    param($Config, [switch]$Expand)
    Set-StrictMode -Off
    foreach ($target in @($Config) + @($Config.proxies)) {
        if ($null -eq $target) { continue }
        foreach ($field in 'appNames', 'excludes') {
            $prop = $target.PSObject.Properties[$field]
            if (-not $prop -or $prop.Value -isnot [array]) { continue }
            $values = $prop.Value
            for ($i = 0; $i -lt $values.Length; $i++) {
                if ($values[$i] -is [string]) {
                    $values[$i] = Convert-XqPathPrefix -Value $values[$i] -Expand:$Expand
                }
            }
        }
    }
    return $Config
}

function Convert-XqConfigForUser {
    param($Config)
    Convert-XqConfigPaths -Config $Config -Expand
}

function Test-XqHasManagedRouteSlots {
    param($Config)
    Set-StrictMode -Off
    $proxies = @($Config.proxies)
    for ($i = 1; $i -lt $proxies.Count; $i++) {
        $pr = $proxies[$i]
        if ($pr -and $pr.PSObject.Properties['id'] -and [string]$pr.id -cmatch '^(xq-slot-|xq-direct-)[0-9]+$') {
            return $true
        }
    }
    return $false
}

function Get-XqDesktopSessionUserSid {
    Set-StrictMode -Off
    $curSession = [Diagnostics.Process]::GetCurrentProcess().SessionId
    if (-not ('XqSetup.WtsNative' -as [type])) {
        Add-Type -Namespace XqSetup -Name WtsNative -MemberDefinition @'
[DllImport("wtsapi32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
public static extern bool WTSQuerySessionInformation(IntPtr hServer, int sessionId, int infoClass, out IntPtr ppBuffer, out int pBytesReturned);
[DllImport("wtsapi32.dll")]
public static extern void WTSFreeMemory(IntPtr pMemory);
'@
    }
    $readField = {
        param([int]$InfoClass)
        $buf = [IntPtr]::Zero
        $bytes = 0
        if (-not [XqSetup.WtsNative]::WTSQuerySessionInformation([IntPtr]::Zero, $curSession, $InfoClass, [ref]$buf, [ref]$bytes) -or $buf -eq [IntPtr]::Zero) {
            return ''
        }
        try { [Runtime.InteropServices.Marshal]::PtrToStringUni($buf) }
        finally { [XqSetup.WtsNative]::WTSFreeMemory($buf) }
    }
    $user = & $readField 5 # WTSUserName
    if ([string]::IsNullOrWhiteSpace($user)) { return $null }
    $domain = & $readField 7 # WTSDomainName
    try {
        $account = if ([string]::IsNullOrWhiteSpace($domain)) { [Security.Principal.NTAccount]::new($user) }
                   else { [Security.Principal.NTAccount]::new($domain, $user) }
        return $account.Translate([Security.Principal.SecurityIdentifier])
    } catch { return $null }
}

function Assert-XqSameDesktopUser {
    param(
        [bool]$IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator),
        $CurrentSid = [Security.Principal.WindowsIdentity]::GetCurrent().User,
        $DesktopSid = $null
    )
    Set-StrictMode -Off
    if (-not $IsAdmin) { return }
    if (-not $PSBoundParameters.ContainsKey('DesktopSid')) {
        $DesktopSid = Get-XqDesktopSessionUserSid
    }
    if ($DesktopSid -and $DesktopSid -ne $CurrentSid) {
        throw '当前正以其他管理员账户运行，会把配置安装到错误的账户。请直接以当前桌面用户双击“一键安装.cmd”，安装器会在需要时自动请求管理员权限。'
    }
}

# 仅在 routes.json 的 controller.clashVergeDataDir 实际发生跨用户前缀替换/展开时重编码，否则保留原文件字节。
function Convert-XqRoutesBytes {
    param([byte[]]$Bytes, [switch]$Expand)
    Set-StrictMode -Off
    if ($null -eq $Bytes -or $Bytes.Length -eq 0) { return ,$Bytes }
    $raw = [Text.Encoding]::UTF8.GetString($Bytes).TrimStart([char]0xfeff)
    if ([string]::IsNullOrWhiteSpace($raw)) { return ,$Bytes }
    $parsed = ConvertFrom-Json -InputObject $raw -NoEnumerate
    if ($parsed -is [pscustomobject] -and $parsed.PSObject.Properties['controller'] -and
        $parsed.controller -is [pscustomobject] -and $parsed.controller.PSObject.Properties['clashVergeDataDir'] -and
        $parsed.controller.clashVergeDataDir -is [string] -and $parsed.controller.clashVergeDataDir.Length -gt 0) {
        $updated = Convert-XqPathPrefix -Value $parsed.controller.clashVergeDataDir -Expand:$Expand
        if ($updated -cne $parsed.controller.clashVergeDataDir) {
            $parsed.controller.clashVergeDataDir = $updated
            $json = ConvertTo-Json -InputObject $parsed -Depth 10
            return ,([Text.UTF8Encoding]::new($false).GetBytes($json))
        }
    }
    return ,$Bytes
}

function New-XqPackageManifest {
    param([string]$AppRoot, $Clash)
    $files = foreach ($file in Get-ChildItem -LiteralPath $AppRoot -Recurse -Force -File) {
        $path = [IO.Path]::GetRelativePath($AppRoot, $file.FullName).Replace('\','/')
        if ($path -eq 'manifest.json') { continue }
        [ordered]@{
            path = $path
            bytes = $file.Length
            sha256 = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        }
    }
    [ordered]@{ version=2; clash=$Clash; files=@($files) }
}

# 新写入的文件可能暂时被杀毒软件或索引服务占用。
function Move-XqDirectoryWithRetry {
    param([string]$Source, [string]$Destination)
    $deadline = [Environment]::TickCount64 + 10000
    while ($true) {
        try {
            [IO.Directory]::Move($Source, $Destination)
            return
        } catch [IO.IOException], [UnauthorizedAccessException] {
            if ([Environment]::TickCount64 -ge $deadline) { throw }
            Start-Sleep -Milliseconds 200
        }
    }
}

function Read-XqPackageManifest {
    param([string]$AppRoot)
    Set-StrictMode -Off
    $hint = '文件可能已被杀毒软件隔离，请检查后重新复制安装包。'
    try {
        $manifest = Get-Content -LiteralPath (Join-Path $AppRoot 'manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch { throw "无法读取 manifest.json。$hint 原因：$($_.Exception.Message)" }
    if ($manifest.version -isnot [long] -or $manifest.version -ne 2) { throw 'manifest.json 版本不符，请重新导出安装包。' }

    $clash = $manifest.clash
    if ($clash -isnot [pscustomobject] -or -not (ConvertFrom-XqClashVersion $clash.version) -or
        $clash.name -isnot [string] -or -not $clash.name.Equals("Clash.Verge_$($clash.version)_x64-setup.exe") -or
        $clash.bytes -isnot [long] -or $clash.bytes -le 0 -or
        $clash.sha256 -isnot [string] -or $clash.sha256 -cnotmatch '^[0-9a-fA-F]{64}\z') {
        throw 'manifest.json 缺少有效的 Clash Verge 安装程序记录，请重新导出安装包。'
    }
    $clashPath = "packages/$($clash.name)"

    $expected = @('setup.ps1','setup-admin.ps1','package.ps1','xq-config.enc',$clashPath)
    foreach ($name in $script:XqWinTunFiles) { $expected += "xq-wintun/$name" }
    foreach ($pkg in Get-XqPinnedPackages) { $expected += "packages/$($pkg.Name)" }

    # 只打开预期路径，忽略复制时附带的其他文件。
    $listed = @{}
    foreach ($entry in $manifest.files) {
        if ($entry.path -notin $expected) { continue }
        if ($listed.ContainsKey($entry.path)) { throw "清单内重复列出 $($entry.path)，请重新导出安装包。" }
        $listed[$entry.path] = $entry
    }
    $entry = $listed[$clashPath]
    if ($entry.path -cne $clashPath -or $entry.bytes -isnot [long] -or $entry.bytes -ne $clash.bytes -or
        $entry.sha256 -isnot [string] -or $entry.sha256 -ne $clash.sha256) {
        throw "清单中的 Clash Verge 记录与 $clashPath 不符。$hint"
    }
    foreach ($path in $expected) {
        $entry = $listed[$path]
        $full = Join-Path $AppRoot $path
        if (-not $entry -or -not [IO.File]::Exists($full)) { throw "安装包缺少 $path。$hint" }
        if ((Get-Item -LiteralPath $full).Length -ne $entry.bytes -or
            (Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash -ne $entry.sha256) {
            throw "安装包文件 $path 与清单不符。$hint"
        }
    }
    foreach ($pkg in Get-XqPinnedPackages) {
        $entry = $listed["packages/$($pkg.Name)"]
        if ($pkg.Bytes -ne $entry.bytes -or $pkg.Sha256 -ne $entry.sha256) {
            throw "$($pkg.Name) 与固定版本不符。$hint"
        }
    }
    # 调用方保留已验证的摘要，等待用户输入和提权期间不再信任磁盘上的脚本。
    # 提权端以区分大小写的哈希表读取参数，只传递校验过的字段。
    [pscustomobject]@{
        Files = $listed
        Clash = [pscustomobject]@{ Name=$clash.name; Version=$clash.version; Bytes=$clash.bytes; Sha256=$clash.sha256 }
    }
}
