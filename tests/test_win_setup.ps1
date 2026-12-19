#requires -Version 7.4
# 在私有目录里模拟两台电脑。用脚本副本和假安装包跑完整的导出、提权、恢复与重试。
$ErrorActionPreference = 'Stop'
$repo = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$work = Join-Path ([IO.Path]::GetTempPath()) ("换机 [1] ' 与 &(测试) " + [guid]::NewGuid().ToString('N'))
$kit = Join-Path $work '源码\tools\win-setup'
$baseScripts = 'WIKI\WIN_PROXIFYRE\scripts'
$scripts = Join-Path $work "源码\$baseScripts"
$cache = Join-Path $work 'cache'
$out = Join-Path $work '输出\一键安装包'
$appDir = Join-Path $out 'app'
$testVersion = '9.8.7-rc'
$testInstaller = 'Clash.Verge_9.8.7-rc_x64-setup.exe'
$testHash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData([Text.Encoding]::ASCII.GetBytes($testInstaller)))
$pass = ConvertTo-SecureString 'test-中文-123456' -AsPlainText -Force
$badPass = ConvertTo-SecureString 'wrong-test-pass' -AsPlainText -Force
$sentinel = 'xq_secret_2A0F7711'
$events = [Collections.Generic.List[string]]::new()
$sim = @{}
$original = @{}
foreach ($key in 'ProgramFiles','USERPROFILE','LOCALAPPDATA','APPDATA','WINDIR','TEMP','TMP',
                 'XQ_WINTUN_ROUTES_FILE','XQ_WINTUN_MIHOMO_ENDPOINT','XQ_WINTUN_ACTIVE') {
    $original[$key] = [Environment]::GetEnvironmentVariable($key)
}

function Assert-SetupTest($Success, $Message) {
    if (-not $Success) { throw $Message }
}
function Write-Fixture([string]$Path, [string]$Value) {
    $null = [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($Path))
    [IO.File]::WriteAllText($Path, $Value)
}
function Use-TestComputer($Name) {
    $script:computer = Join-Path $work $Name
    $env:USERPROFILE = Join-Path $computer "用户\$Name"
    $env:LOCALAPPDATA = Join-Path $env:USERPROFILE 'AppData\Local'
    $env:APPDATA = Join-Path $env:USERPROFILE 'AppData\Roaming'
    $env:ProgramFiles = Join-Path $computer 'Program Files'
    $env:WINDIR = Join-Path $computer 'Windows'
    $script:docs = Join-Path $computer '重定向文档'
    $script:profileDir = Join-Path $docs 'PowerShell'
    $script:dataDir = Join-Path $env:APPDATA 'io.github.clash-verge-rev.clash-verge-rev'
    $script:tunDir = Join-Path $env:LOCALAPPDATA 'xq-wintun'
    $script:configFile = Join-Path $env:ProgramFiles 'ProxiFyre\app-config.json'
    $script:restorePaths = @{
        'Microsoft.PowerShell_profile.ps1' = Join-Path $profileDir 'Microsoft.PowerShell_profile.ps1'
        'xq_common.ps1' = Join-Path $profileDir 'xq_common.ps1'
        'routes.json' = Join-Path $tunDir 'routes.json'
        'ui-settings.json' = Join-Path $env:LOCALAPPDATA 'ProxiFyreUI\ui-settings.json'
    }
    foreach ($dir in $env:ProgramFiles,$env:APPDATA,$env:LOCALAPPDATA,$docs) { $null = [IO.Directory]::CreateDirectory($dir) }
    $sim.Clear()
    $sim.Node = 'REJECT'
    $sim.Tray = $false
    $sim.Verify = 'PASS'
    $sim.BusyProgram = 'other-app'
    $sim.Processes = @()
    $sim.Answer = 'n'
    $sim.VcCode = 0
    $sim.VergeCode = 2
    $sim.VergeDir = Join-Path $env:ProgramFiles 'Clash Verge'
    $events.Clear()
}
function Get-TestSnapshot {
    # 日志另查。包括时间戳，以便发现相同内容的重复写入。
    @(foreach ($f in Get-ChildItem -LiteralPath $computer -Recurse -File -Force) {
        if ($f.Directory.Name -eq 'xq-setup') { continue }
        $time = if ($f.Extension -ne '.exe' -and $f.Name -ne 'xq_wintun.ps1') { $f.LastWriteTimeUtc.Ticks }
        "$($f.FullName)|$time|$((Get-FileHash -LiteralPath $f.FullName).Hash)"
    }) -join '|'
}

# 只允许以下模拟操作。真实的校验、槽位合并和副本同步仍由 xq_wintun.ps1 完成。
function Get-ItemProperty($LiteralPath, $ErrorAction) {
    switch ($LiteralPath) {
        'HKLM:\SYSTEM\CurrentControlSet\Control\CI\Policy' {
            if ($sim.ContainsKey('Sac')) { return @{VerifiedAndReputablePolicyState=$sim.Sac} }
        }
        'HKLM:\SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64' {
            if ($sim.ContainsKey('Vc')) { return @{Installed=[int]$sim.Vc} }
        }
        'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\Clash Verge' {
            if ($sim.Version) { return @{DisplayVersion=$sim.Version; InstallLocation=('"'+$sim.VergeDir+'"')} }
        }
        default { throw "意外的注册表项 $LiteralPath" }
    }
    if ($ErrorAction -ne 'SilentlyContinue') { throw "注册表项不存在 $LiteralPath" }
}
function Get-Item($LiteralPath, $ErrorAction, [switch]$Force) {
    $fi = Microsoft.PowerShell.Management\Get-Item -LiteralPath $LiteralPath -Force:$Force -ErrorAction Stop
    if ($fi.Extension -eq '.dll') {
        $version = if ($sim.OldDll -eq $fi.Name) { '14.44.35210.0' } else { '14.52.37025.0' }
        return @{VersionInfo=@{FileVersion=$version}}
    }
    $fi
}
function Get-AuthenticodeSignature($LiteralPath) {
    if (-not [IO.File]::Exists($LiteralPath)) { throw '未验证实际文件' }
    if ([IO.Path]::GetFileName($LiteralPath) -eq $sim.InvalidSignature) { return @{Status='NotTrusted'} }
    @{Status='Valid'}
}
function Throw-TestHttpError([int]$Status) {
    $response = [Net.Http.HttpResponseMessage]::new([Net.HttpStatusCode]$Status)
    throw [Microsoft.PowerShell.Commands.HttpResponseException]::new('模拟请求失败',$response)
}
function Invoke-RestMethod($Method, $Uri, $Headers, $Proxy, $TimeoutSec) {
    $events.Add('查询')
    if (-not $sim.GitHub -or $Method -ne 'GET' -or $Proxy -cne 'socks5://127.0.0.1:4097' -or
        $Uri -cne "https://api.github.com/repos/clash-verge-rev/clash-verge-rev/releases/tags/v$testVersion" -or
        $Headers.Count -ne 1 -or $Headers.Accept -cne 'application/vnd.github+json' -or $args.Count) {
        throw '意外的 GitHub 请求'
    }
    if ($sim.GitHub -in 403,404,429) { Throw-TestHttpError $sim.GitHub }
    if ($sim.GitHub -eq '断网') { throw '模拟网络失败' }
    $asset = [pscustomobject]@{
        name=$testInstaller; size=[long]$testInstaller.Length; digest="sha256:$testHash"
        browser_download_url='https://example.invalid/不应使用'
    }
    switch ($sim.GitHub) {
        '零大小' { $asset.size=0L }
        '负大小' { $asset.size=-1L }
        '小数大小' { $asset.size=1.5 }
        '字符串大小' { $asset.size=[string]$asset.size }
        '无大小' { $asset.PSObject.Properties.Remove('size') }
        '无摘要' { $asset.PSObject.Properties.Remove('digest') }
        '摘要格式' { $asset.digest='sha256:bad' }
        '无文件' { $asset.name=$testInstaller.ToLowerInvariant() }
    }
    [pscustomobject]@{assets=@(
        [pscustomobject]@{name="$testInstaller.sig"}
        [pscustomobject]@{name=$testInstaller.Replace('_x64-','_x64_fixed_webview2-')}
        $asset
    )}
}
function Invoke-WebRequest($Uri, $OutFile, $Proxy, $TimeoutSec) {
    if ($sim.TryDownload) { $events.Add('意外下载'); throw '不应请求下载' }
    if ($Uri -like '*github.com/*') {
        $events.Add('下载Clash')
        if (-not $sim.GitHub -or $Proxy -cne 'socks5://127.0.0.1:4097' -or $args.Count -or
            $Uri -cne "https://github.com/clash-verge-rev/clash-verge-rev/releases/download/v$testVersion/$testInstaller" -or
            [IO.Path]::GetDirectoryName($OutFile) -ne $cache -or [IO.Path]::GetFileName($OutFile) -eq $testInstaller) {
            throw '意外的 GitHub 下载'
        }
        $content = switch ($sim.GitHub) {
            '大小' { '短' }
            '摘要' { $testInstaller.ToLowerInvariant() }
            default { $testInstaller }
        }
        Write-Fixture $OutFile $content
        if ($sim.DownloadStatus) { Throw-TestHttpError $sim.DownloadStatus }
        if ($sim.GitHub -eq '中断') { throw '模拟下载中断' }
        return
    }
    if ($Proxy -ne 'socks5://127.0.0.1:4097' -or $Uri -notmatch '/VC_redist.x64.exe$') { throw '下载地址或上游错误' }
    $events.Add('下载')
    $content = if ($sim.BadHash) { 'XC_redist.x64.exe' } else { 'VC_redist.x64.exe' }
    Write-Fixture $OutFile $content
}
function Get-Process($Name, $Id, $ErrorAction) {
    $session = [Diagnostics.Process]::GetCurrentProcess().SessionId
    $items = @(
        if ($sim.Launcher) { [pscustomobject]@{ProcessName=$sim.Launcher; Id=101; SessionId=$session+10} }
        if ($sim.Busy) { [pscustomobject]@{ProcessName=$sim.BusyProgram; Id=102; SessionId=$session} }
        if ($sim.Tray) { [pscustomobject]@{ProcessName='xq-tun-tray'; Id=103; SessionId=$session} }
        if ($sim.Online) { [pscustomobject]@{ProcessName='verge-mihomo'; Id=104; SessionId=($sim.MihomoSession ?? $session)} }
        foreach ($processName in $sim.Processes) {
            [pscustomobject]@{ProcessName=$processName; Id=105; SessionId=$session} |
                Add-Member -MemberType ScriptMethod -Name WaitForExit -Value { $this.Stopped } -PassThru
        }
    )
    $found = $false
    foreach ($proc in $items) {
        if ($Id -and $proc.Id -notin $Id) { continue }
        if ($Name -and -not ($Name | Where-Object { $proc.ProcessName -like $_ })) { continue }
        $found = $true
        $proc | Add-Member -NotePropertyName Name -NotePropertyValue $proc.ProcessName -PassThru
    }
    if (-not $found -and $ErrorAction -ne 'SilentlyContinue') { throw "进程不存在 $Name $Id" }
}
function Get-NetTCPConnection($State, $LocalPort, $ErrorAction) {
    if ($State -ne 'Listen') { throw '未按监听状态查询端口' }
    if ($sim.Busy -and (-not $LocalPort -or $sim.Busy -in $LocalPort)) { @{LocalPort=$sim.Busy; OwningProcess=102} }
    if ($sim.Online -and (-not $LocalPort -or 4097 -in $LocalPort)) { @{LocalPort=4097; OwningProcess=104} }
}
function Stop-Process($InputObject, [switch]$Force, $ErrorAction) {
    if ($InputObject.ProcessName -notin 'clash-verge','verge-mihomo','verge-mihomo-alpha' -or
        $InputObject.ProcessName -notin $sim.Processes) { throw '不应结束其他进程' }
    Assert-SetupTest ([IO.File]::ReadAllText("$dataDir\profiles\user.yaml") -eq '旧内容') '应先关闭进程再替换目录'
    $sim.Processes = @($sim.Processes -ne $InputObject.ProcessName)
    $InputObject | Add-Member -NotePropertyName Stopped -NotePropertyValue $true
}
function Get-Service($Name, $ErrorAction) {
    if ($Name -ne 'ProxiFyreService') { throw '服务名错误' }
    if ($sim.Service) { return [pscustomobject]@{ Status=$sim.Service } }
    if ($ErrorAction -ne 'SilentlyContinue') { throw '服务不存在' }
}
function Stop-Service($Name, [switch]$Force, $ErrorAction) {
    if ($Name -ne 'ProxiFyreService' -or $sim.Service -ne 'Running') { throw '不应停止此服务' }
    $events.Add('停服务')
    $sim.Service = 'Stopped'
}
function Start-Service { throw '意外启动服务' }
function Restart-Service { throw '意外重启服务' }
function Start-Process($FilePath, $ArgumentList, [switch]$Wait, [switch]$PassThru) {
    if (-not $Wait -or -not $PassThru -or -not [IO.File]::Exists($FilePath) -or
        -not $FilePath.StartsWith("$env:ProgramFiles\") -or $args.Count) { throw "意外启动程序 $FilePath" }
    $events.Add([IO.Path]::GetFileName($FilePath))
    $sim.Stage = [IO.Path]::GetDirectoryName($FilePath)
    Assert-SetupTest ($sim.UnblockedCopy -eq $FilePath) '未在运行前解除暂存文件锁定'
    if ($FilePath -like '*\VC_redist.x64.exe' -and ($ArgumentList -join ' ') -eq '/install /quiet /norestart') {
        if ($sim.VcCode -eq 0) {
            $sim.Vc = $true
            $sim.OldDll = $null
            foreach ($name in 'ucrtbase','msvcp140','msvcp140_atomic_wait','vcruntime140','vcruntime140_1') {
                Write-Fixture "$env:WINDIR\System32\$name.dll" 'DLL'
            }
        }
        return @{ExitCode=$sim.VcCode}
    }
    if ([IO.Path]::GetFileName($FilePath) -ceq $testInstaller -and ($ArgumentList -join ' ') -eq '/S') {
        if ($sim.VergeCode -eq 2) {
            $sim.Version = $sim.InstalledVersion ?? $testVersion
            Write-Fixture "$($sim.VergeDir)\clash-verge.exe" '测试程序'
        }
        return @{ExitCode=$sim.VergeCode}
    }
    throw '安装命令不正确'
}
function Read-Host($Prompt, [switch]$AsSecureString) {
    if ($AsSecureString) {
        $events.Add('密码')
        if ($sim.DifferentPasswords -and $events.Count -eq 1) { return $pass.Copy() }
        return $badPass.Copy()
    }
    $events.Add('确认')
    $sim.Answer
}
function Unblock-File($LiteralPath, $ErrorAction) {
    if ($LiteralPath.StartsWith("$env:ProgramFiles\")) {
        if (-not [IO.File]::Exists($LiteralPath)) { throw '应先暂存安装程序' }
        $sim.UnblockedCopy = $LiteralPath
        return
    }
    if (-not $LiteralPath.StartsWith("$out\") -or $ErrorAction -ne 'SilentlyContinue') { throw '解除锁定参数不符' }
    $sim.Unblocked = $true
}
function Invoke-TestTunAdmin {
    if (-not (Test-XqProxiFyreConfig -BeforeInstall).Valid) { throw '配置无效' }
    $events.Add('提权2')
    $sim.Service = 'Running'
}
function Invoke-SetupCopy($Expected, $Params=@{}, $Pattern) {
    $events.Clear()
    $sim.Unblocked = $false
    if (-not $Params.ContainsKey('Password')) { $Params.Password=$pass }
    $global:LASTEXITCODE = 0
    $output = & "$appDir\setup.ps1" -DocumentsDir $docs @Params *>&1 | Out-String
    $sim.Screen = $output
    if ($output.Contains($sentinel)) { throw '控制台泄露配置' }
    if ($Params.Check -and $sim.Unblocked) { throw '只读预检时解除了文件锁定' }
    if ($LASTEXITCODE -ne $Expected -or ($Pattern -and $output -notmatch $Pattern)) {
        throw "安装结果不符，期望 $Expected $Pattern，实际 $LASTEXITCODE $events $output"
    }
}

function Assert-SetupOutput([string]$Pattern) {
    $last = Get-ChildItem -LiteralPath "$env:LOCALAPPDATA\xq-setup" -Filter 'setup-*.log' |
        Sort-Object Name -Descending | Select-Object -First 1
    $logText = [IO.File]::ReadAllText($last.FullName)
    Assert-SetupTest ($sim.Screen -match $Pattern -and $logText -match $Pattern) "屏幕或日志缺少 $Pattern"
}

# 用假的 MSI 和安装入口走 cmd.exe，覆盖含中文、空格、括号、! 和 & 的路径。
function Test-SetupBatch {
    $root = Join-Path $work '入口!1'
    $batch = [IO.File]::ReadAllText("$out\一键安装.cmd")
    $batch = $batch.Replace('"%SystemRoot%\System32\msiexec.exe"', 'echo MSI-OK').Replace('/passive /norestart', '/passive /norestart & cmd.exe /d /c exit 1618')
    $batch = $batch.Replace('%ProgramFiles%\PowerShell\7\pwsh.exe', '%XQ_TEST_PWSH%').Replace('%ProgramW6432%\PowerShell\7\pwsh.exe', '%XQ_TEST_PWSH_W64%').Replace('pause','rem')
    $batch = $batch.Replace('"%SystemRoot%\System32\net.exe" use %drive%', 'cmd.exe /d /c exit 1')
    if ($batch -match 'msiexec\.exe[" ]+\/i|%ProgramFiles%|%ProgramW6432%|net\.exe' -or $batch -notmatch 'echo MSI-OK /i') {
        throw '未隔离批处理入口'
    }
    Write-Fixture "$root\一键安装.cmd" $batch
    Write-Fixture "$root\app\setup.ps1" 'if (($args -join "|") -eq "-Yes|A B & (C)") { exit 17 } else { exit 18 }'
    Copy-Item -LiteralPath "$appDir\package.ps1" -Destination "$root\app"
    $msi = 'PowerShell-7.6.11-win-x64.msi'
    Write-Fixture "$root\app\packages\$msi" $msi
    $psi = [Diagnostics.ProcessStartInfo]::new("$env:SystemRoot\System32\cmd.exe", '/d /v:off /s /c ""%XQ_TEST_BATCH%\一键安装.cmd" -Yes "A B & (C)""')
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.Environment['XQ_TEST_BATCH'] = $root
    $psi.Environment['PROCESSOR_ARCHITECTURE'] = 'AMD64'
    [void]$psi.Environment.Remove('ProgramW6432')
    foreach ($case in @(
        @{Exe="$PSHOME\pwsh.exe"; Code=17; Install=$false}
        @{Exe="$env:SystemRoot\System32\whoami.exe"; Code=1; Install=$true}
        @{Exe="$root\pwsh.exe"; Code=1; Install=$true}
        @{Exe="$root\pwsh.exe"; Code=1; Install=$false; Damaged=$true}
    )) {
        if ($case.Damaged) { Write-Fixture "$root\app\packages\$msi" 'bad' }
        $psi.Environment['XQ_TEST_PWSH'] = $case.Exe
        $p = [Diagnostics.Process]::Start($psi)
        try {
            $result = $p.StandardOutput.ReadToEnd()
            $p.WaitForExit()
            Assert-SetupTest ($p.ExitCode -eq $case.Code -and ($result -match 'MSI-OK /i ".+\.msi" /passive /norestart') -eq $case.Install) "批处理调用错误 $result"
            if ($case.Install) { Assert-SetupTest ($result -match '1618') '未显示 MSI 退出码' }
        } finally { $p.Dispose() }
    }
    # 32-bit WOW64 cmd.exe: %ProgramFiles% points to x86 (missing pwsh), must find 64-bit pwsh via %ProgramW6432% without running MSI.
    $psi.Environment['PROCESSOR_ARCHITECTURE'] = 'x86'
    $psi.Environment['PROCESSOR_ARCHITEW6432'] = 'AMD64'
    $psi.Environment['ProgramW6432'] = 'C:\Program Files'
    $psi.Environment['XQ_TEST_PWSH'] = "$root\missing-x86-pwsh.exe"
    $psi.Environment['XQ_TEST_PWSH_W64'] = "$PSHOME\pwsh.exe"
    $pWow = [Diagnostics.Process]::Start($psi)
    try {
        $resWow = $pWow.StandardOutput.ReadToEnd(); $pWow.WaitForExit()
        Assert-SetupTest ($pWow.ExitCode -eq 17 -and $resWow -notmatch 'MSI-OK') "32 位 WOW64 cmd 未通过 ProgramW6432 找到 64 位 pwsh: code=$($pWow.ExitCode) out=$resWow"
    } finally { $pWow.Dispose() }
    $psi.Environment['PROCESSOR_ARCHITECTURE'] = 'AMD64'
    [void]$psi.Environment.Remove('PROCESSOR_ARCHITEW6432')
    [void]$psi.Environment.Remove('ProgramW6432')

    # Simulate cmd.exe AutoRun prefix output (including "a&b" CALL bypass, wildcards and delayed expansion tokens) before certutil output.
    $autoRunTxt = Join-Path $root 'autorun.txt'
    $msiHash = [regex]::Match([IO.File]::ReadAllText("$root\app\package.ps1"), "PowerShell-.*?Sha256='([0-9a-fA-F]{64})'").Groups[1].Value
    $crafted = $msiHash.Substring(0, 1) + ';*.*' + ('.' * 59)
    [IO.File]::WriteAllLines($autoRunTxt, @('"a&b"', '"a&&exit /b 0"', '"a"&b', '"!h!"', '.*', $crafted, 'Active code page: 65001'), [Text.Encoding]::ASCII)
    $autoRunBatch = $batch.Replace('%SystemRoot%\System32\certutil.exe', 'type "%XQ_TEST_BATCH%\autorun.txt" ^& "%SystemRoot%\System32\certutil.exe"')
    Write-Fixture "$root\一键安装.cmd" $autoRunBatch
    Write-Fixture "$root\app\packages\$msi" $msi
    $psi.Environment['XQ_TEST_PWSH'] = "$root\pwsh.exe"
    $pOk = [Diagnostics.Process]::Start($psi)
    try {
        $resOk = $pOk.StandardOutput.ReadToEnd(); $pOk.WaitForExit()
        Assert-SetupTest ($resOk -match 'MSI-OK /i ".+\.msi" /passive /norestart') "AutoRun 输出误拦了有效 MSI: $resOk"
    } finally { $pOk.Dispose() }
    [IO.File]::Delete("$root\app\package.ps1")
    try {
        $pMissing = [Diagnostics.Process]::Start($psi)
        try {
            $resMissing = $pMissing.StandardOutput.ReadToEnd(); $pMissing.WaitForExit()
            Assert-SetupTest ($pMissing.ExitCode -eq 1 -and $resMissing -notmatch 'MSI-OK') "缺少 package.ps1 时未拒绝 MSI: $resMissing"
        } finally { $pMissing.Dispose() }
    } finally { Copy-Item -LiteralPath "$appDir\package.ps1" -Destination "$root\app" }
    Write-Fixture "$root\app\packages\$msi" 'bad'
    $pBad = [Diagnostics.Process]::Start($psi)
    try {
        $resBad = $pBad.StandardOutput.ReadToEnd(); $pBad.WaitForExit()
        Assert-SetupTest ($pBad.ExitCode -eq 1 -and $resBad -notmatch 'MSI-OK') "AutoRun 特殊输出绕过了损坏 MSI 校验: $resBad"
    } finally { $pBad.Dispose() }
}
function Invoke-ExportCopy($Destination, $Pattern, $Password=$pass) {
    # 测试临时目录本身也可能位于工作树。仅模拟两台电脑自己的 Git 标记。
    function Test-Path($LiteralPath, $PathType='Any') {
        if ([IO.Path]::GetFileName($LiteralPath) -eq '.git' -and
            -not $LiteralPath.StartsWith("$work\", [StringComparison]::OrdinalIgnoreCase)) { return $false }
        Microsoft.PowerShell.Management\Test-Path -LiteralPath $LiteralPath -PathType $PathType
    }
    $events.Clear()
    $global:LASTEXITCODE = 0
    $output = & "$kit\export.ps1" -OutDir $Destination -CacheDir $cache -DocumentsDir $docs -Password $Password *>&1 | Out-String
    if ($output.Contains($sentinel)) { throw '导出时泄露配置' }
    if ($Pattern) {
        if ($LASTEXITCODE -ne 1 -or $output -notmatch "(?m)^\[失败\] .*(?:$Pattern)" -or
            [IO.Directory]::Exists($Destination)) { throw "应拒绝导出 $Pattern $output" }
        if (Get-ChildItem -LiteralPath (Split-Path -Parent $Destination) -Force | Where-Object Name -ne '.git') { throw '失败后残留导出文件' }
    } elseif ($LASTEXITCODE) { throw "导出失败 $output" }
}

try {
    $null = [IO.Directory]::CreateDirectory($work)
    $env:TEMP = $env:TMP = $work
    $env:XQ_WINTUN_ROUTES_FILE = $env:XQ_WINTUN_MIHOMO_ENDPOINT = $env:XQ_WINTUN_ACTIVE = $null
    Use-TestComputer '老用户'
    $null = [IO.Directory]::CreateDirectory((Split-Path -Parent $kit))
    $null = [IO.Directory]::CreateDirectory((Split-Path -Parent $scripts))
    Copy-Item -LiteralPath "$repo\tools\win-setup" -Destination $kit -Recurse
    Copy-Item -LiteralPath "$repo\$baseScripts" -Destination $scripts -Recurse
    . "$kit\package.ps1"
    $pins = @(Get-XqPinnedPackages)
    Assert-SetupTest ($pins.Count -eq 4 -and -not ($pins.Name -like 'Clash.Verge_*')) '固定安装程序错误'
    # 只读取原安装脚本的常量表。
    $source = [IO.File]::ReadAllText("$scripts\install.ps1")
    foreach ($var in 'WinpkMsi','ProxiFyreMsi') {
        $literal = [regex]::Match($source, '(?ms)^\$'+$var+'\s*=\s*\[ordered\](@\{.*?^\})').Groups[1].Value
        $expected = [Management.Automation.Language.Parser]::ParseInput($literal,[ref]$null,[ref]$null).EndBlock.Statements[0].PipelineElements[0].Expression.SafeGetValue()
        $pin = $pins | Where-Object Name -eq $expected.Name
        foreach ($field in 'Name','Bytes','Sha256','Signed','Url') {
            Assert-SetupTest ($pin.$field -ceq $expected[$field]) "$var 的 $field 与 install.ps1 不一致"
        }
    }
    Write-Host '[PASS] 两份 MSI 的文件名、长度、摘要、签名要求和地址一致'

    $plain = [byte[]](0,1,2,255,0)
    $encrypted = Protect-XqConfig -Bytes $plain -Password $pass
    $again = Protect-XqConfig -Bytes $plain -Password $pass
    Assert-SetupTest (-not [Linq.Enumerable]::SequenceEqual($encrypted,$again)) '加密未使用随机数'
    Assert-SetupTest ([Linq.Enumerable]::SequenceEqual($plain,(Unprotect-XqConfig $encrypted $pass))) '加解密往返失败'
    $again[-1] = $again[-1] -bxor 1
    $wrong = try { Unprotect-XqConfig $encrypted $badPass } catch { $_.Exception.Message }
    $damage = try { Unprotect-XqConfig $again $pass } catch { $_.Exception.Message }
    Assert-SetupTest ($wrong -match '密码' -and $wrong -ceq $damage) '密码错误或篡改未拦截'
    Write-Host '[PASS] 加解密、错误密码和密文篡改'

    # 测试包使用同名小文件，大小和 SHA-256 都按测试内容计算。
    $table = [IO.File]::ReadAllText("$kit\package.ps1")
    foreach ($pin in $pins) {
        $bytes = [Text.Encoding]::ASCII.GetBytes($pin.Name)
        $hash = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($bytes))
        $table = $table.Replace([string]$pin.Bytes,[string]$bytes.Length).Replace($pin.Sha256,$hash)
    }
    # 保留实际目录移动和重试逻辑，只模拟指定的一次提交失败。
    $table = $table.Replace('function Move-XqDirectoryWithRetry ', 'function Move-TestDirectory ')
    Write-Fixture "$kit\package.ps1" ($table + @'

function Move-XqDirectoryWithRetry($Source,$Destination) {
    if ($sim.FailMove -and $Destination -eq $dataDir -and [IO.Path]::GetFileName($Source) -like 'xq-clash-*') {
        $events.Add('目录提交失败')
        throw '模拟目录提交失败'
    }
    Move-TestDirectory $Source $Destination
}
'@)
    $mutex = 'Local\XqSetupTest-' + [guid]::NewGuid().ToString('N')
    foreach ($path in "$kit\setup-admin.ps1","$scripts\xq_wintun.ps1","$kit\setup.ps1") {
        $copy = [IO.File]::ReadAllText($path).Replace('Global\XqWinTunConfig_v1',$mutex).Replace('Global\XqWinTunInstall_v1',"$mutex-i").Replace('Local\XqWinTunTray_',"$mutex-t")
        Write-Fixture $path $copy
    }
    Write-Fixture "$scripts\setup-elevation.ps1" @'
function Invoke-XqSetupAdmin([string]$Command, [string]$FailureHint) {
    if ($Command -ne 'Invoke-TestTunAdmin') { $events.Add('提权1') }
    if ($sim.ChangeAdmin) { [IO.File]::AppendAllText("$appDir\setup-admin.ps1", ' ') }
    if ($sim.ChangeInstaller) { Write-Fixture "$appDir\packages\VC_redist.x64.exe" 'XC_redist.x64.exe' }
    if ($sim.ChangeConfig) { Write-Fixture $configFile '提权时修改' }
    & ([scriptblock]::Create($Command))
}
'@
    Write-Fixture "$scripts\install.ps1" @'
param([switch]$StopProxifier, [switch]$StartService, [string]$CacheDir)
if (-not $StopProxifier -or -not $StartService -or $args.Count -or
    [IO.Path]::GetFullPath($CacheDir) -ne "$appDir\packages") { throw 'WIN TUN 安装参数错误' }
foreach ($path in $restorePaths.Values) { if (-not [IO.File]::Exists($path)) { throw '配置恢复次序不对' } }
if (-not $sim.MainReady) { throw '主端口尚未就绪' }
Write-Host '检查模拟安装环境'
Write-Warning '托盘可能随窗口关闭'
if ($sim.TryDownload) {
    $events.Add('请求下载')
    Invoke-WebRequest -Uri 'https://example.invalid/package.msi'
}
if ($sim.InstallError) { throw 'WinpkFilter MSI 安装失败: 1603' }
. "$PSScriptRoot\setup-elevation.ps1"
Invoke-XqSetupAdmin -Command 'Invoke-TestTunAdmin'
$dest = Join-Path $env:LOCALAPPDATA 'xq-wintun'
Write-Fixture "$dest\xq-tun-run.exe" '启动壳'
Write-Fixture "$dest\xq-tun-tray.exe" '托盘'
Copy-Item -LiteralPath "$PSScriptRoot\xq_wintun.ps1" -Destination $dest -Force
$sim.Tray = $true
if ($sim.LostService) { $sim.Service='Stopped' }
$events.Add('托盘')
'@
    $fakeControl = @'
function Invoke-XqWinTunAdmin { throw '槽位同步不应提权' }
function Start-XqDesktopProcess($FilePath, $Arguments='', [int]$TimeoutMs=3000) {
    if ($FilePath -ne "$($sim.VergeDir)\clash-verge.exe" -or -not [IO.File]::Exists($FilePath) -or
        $TimeoutMs -le 3000 -or -not [IO.File]::Exists("$dataDir\verge.yaml") -or
        -not [IO.File]::Exists($configFile)) { throw '桌面启动参数或顺序错误' }
    $events.Add('启动')
    $sim.Online = -not $sim.FailStart
    return $sim.Online
}
function Resolve-XqMihomoController($RoutesConfig) {
    if ($sim.Online) { @{Kind='Http'; Url='http://127.0.0.1:12345'} }
}
function Invoke-XqMihomoApi([string]$Path, $Method='GET', $BodyObject, $TimeoutMs, $Controller) {
    if (-not $sim.Online) { throw $sentinel }
    if ($Method -eq 'GET' -and $Path -eq '/version') { return @{version='test'} }
    if ($Method -eq 'GET' -and $Path -eq '/proxies') {
        return [pscustomobject]@{proxies=[pscustomobject]@{
            '组 / A'=[pscustomobject]@{type='Selector';name='组 / A';now=$sim.Node;all=@('REJECT',$sentinel,'自选')}
            '自动'=[pscustomobject]@{type='URLTest';name='自动';now='忽略'}
        }}
    }
    if ($Method -eq 'PUT' -and $Path -eq ('/proxies/'+[uri]::EscapeDataString('组 / A')) -and $BodyObject.name -ceq $sentinel) {
        if ($sim.NotReady) { $sim.NotReady=$false; throw $sentinel }
        $events.Add('选节点')
        $sim.Node=$BodyObject.name
        return
    }
    throw '控制器请求错误'
}
function Test-XqSocks5Upstream($ProxyHost,$ProxyPort,$TimeoutMs) {
    if ($ProxyHost -ne '127.0.0.1' -or $ProxyPort -notin 4097,18201,16880) { throw 'SOCKS5 地址不符' }
    $ok = $sim.Online -and $ProxyPort -ne 16880
    if ($ProxyPort -eq 4097) {
        if ($sim.WaitUdp) {
            $sim.WaitUdp = $false
            return [pscustomobject]@{Reachable=$true;Socks5Tcp=$true;UdpAssociate=$false}
        }
        $sim.MainReady = $ok
    }
    $sim["Probe$ProxyPort"]=$true
    [pscustomobject]@{Reachable=$ok;Socks5Tcp=$ok;UdpAssociate=$ok}
}
function xq_wintun {
    if (($args -join ' ') -ne 'status -Verify') { throw '未执行公网验证' }
    $events.Add('验收')
    Write-Host '  启动壳          : C:\Users\skip-fail\xq-tun-run.exe'
    Write-Host "  端到端保护自检  : $($sim.Verify) (模拟公网检查)"
}
'@
    [IO.File]::AppendAllText("$scripts\xq_wintun.ps1",[Environment]::NewLine+$fakeControl)
    . "$scripts\xq_wintun.ps1"
    $allowed = @('verge.yaml','config.yaml','profiles.yaml','dns_config.yaml','cache.db','.update-interval-migrated',
        '.encryption_key','Country.mmdb','ASN.mmdb','geoip.dat','geosite.dat','profiles/user.yaml','providers/nested/订阅')
    foreach ($file in $allowed + @('window_state.json','clash-verge.yaml','logs/log.txt','profiles/test.bak','providers/xx.bak-2020','SingletonLock')) {
        Write-Fixture "$dataDir\$file" "$sentinel-$file"
    }
    $routesText = '{"routes":[{"name":"lab","port":18201,"mode":"mihomo","group":"组 / A"},{"name":"v2rayn","port":16880,"mode":"direct"}]}'
    Write-Fixture $restorePaths['routes.json'] $routesText
    Write-Fixture $restorePaths['ui-settings.json'] '{"test":"私有"}'
    $null = [IO.Directory]::CreateDirectory($profileDir)
    foreach ($file in 'Microsoft.PowerShell_profile.ps1','xq_common.ps1') {
        [IO.File]::WriteAllText($restorePaths[$file],"# $sentinel-$file，注释里的 xq_local.ps1 不算加载",[Text.Encoding]::Unicode)
    }
    Write-Fixture "$profileDir\xq_local.ps1" "# $sentinel-只属于源机"
    $oldPaths = $restorePaths
    $oldData = $dataDir
    $launcher = "$tunDir\xq-tun-run.exe"
    Write-Fixture $launcher '已安装'
    $sourceConfig = [ordered]@{
        bypassLan=$true
        proxies=@([ordered]@{
            appNames=@($launcher,"$env:APPDATA\App.exe")
            includeChildren=$true
            socks5ProxyEndpoint='127.0.0.1:4097'
            supportedProtocols=@('TCP','UDP')
            supportedAddressFamilies=@('IPv4')
        })
        excludes=@("$env:USERPROFILE\test.exe",'other.exe',"$($env:USERPROFILE)b\test.exe")
    }
    Write-Fixture $configFile (Merge-XqProxiFyreRouteSlots ($sourceConfig | ConvertTo-Json -Depth 8) (Get-XqRoutesConfig) $launcher)
    Assert-SetupTest (Test-XqProxiFyreConfig).Valid '测试源配置无效'
    Write-Fixture "$work\git\.git" 'gitdir: 模拟'
    $null = [IO.Directory]::CreateDirectory((Split-Path -Parent $out))
    Invoke-ExportCopy "$work\git\失败" 'git'
    Invoke-ExportCopy $out '未找到.*Clash Verge' $null
    Assert-SetupTest (-not $events.Count) '未安装时仍提示密码或下载'
    $sim.Version=$testVersion
    Invoke-ExportCopy $out '未找到.*Clash Verge' $null
    Assert-SetupTest (-not $events.Count) '缺少程序时仍提示密码或下载'
    Write-Fixture "$($sim.VergeDir)\clash-verge.exe" '测试程序'
    $badVersions = @('９.８.７','9999999999.0.0','9.8.7-.','9.8.7-..')
    foreach ($simVersion in $badVersions + @('9.8','9.8.7+build','9.8.7-rc\bad',"9.8.7`n")) {
        $sim.Version=$simVersion
        Invoke-ExportCopy $out 'Clash Verge.*版本号.*无效' $null
        Assert-SetupTest (-not $events.Count) '无效版本仍提示密码或下载'
    }
    $sim.Version="v9.`t8.`u{202e}7"
    Invoke-ExportCopy $out 'DisplayVersion.*无效：v9\.8\.7。' $null
    Assert-SetupTest (-not $events.Count) '版本号含控制字符时仍提示密码或下载'
    $sim.Version=$testVersion
    Invoke-ExportCopy $out '控制|Mihomo|Clash Verge'
    $sim.Online=$true
    $sim.Node=$sentinel
    $null = [IO.Directory]::CreateDirectory($cache)
    foreach ($case in @(
        @{Mode=404; Text='找不到.*发布版本.*404'}
        @{Mode=403; Text='次数受限.*403'}
        @{Mode=429; Text='次数受限.*429'}
        @{Mode='无文件'; Text='找不到安装程序'}
        @{Mode='无摘要'; Text='未公布.*SHA-256'}
        @{Mode='摘要格式'; Text='未公布.*SHA-256'}
        foreach ($mode in '零大小','负大小','小数大小','字符串大小','无大小') {
            @{Mode=$mode; Text='文件大小无效'}
        }
        @{Mode='断网'; Text='网络'}
        @{Mode='中断'; Text='网络'; Download=$true}
        @{Mode='下载404'; Text='找不到安装程序.*404'; Download=$true; Status=404}
        @{Mode='下载403'; Text='次数受限.*403'; Download=$true; Status=403}
        @{Mode='下载429'; Text='次数受限.*429'; Download=$true; Status=429}
        @{Mode='大小'; Text='大小不符'; Download=$true}
        @{Mode='摘要'; Text='SHA-256 不符'; Download=$true}
    )) {
        $sim.GitHub=$case.Mode
        $sim.DownloadStatus=$case.Status
        Invoke-ExportCopy $out ($case.Text+'.*GitHub 发布页 .*?/tag/v9\.8\.7-rc 下载 '+[regex]::Escape($testInstaller)+'.*tools.*重新导出') $null
        $calls = if ($case.Download) { '查询,下载Clash' } else { '查询' }
        Assert-SetupTest (($events -join ',') -eq $calls -and -not (Get-ChildItem -LiteralPath $cache -Force)) "下载失败后提示密码或缓存有残留 $($case.Mode)"
    }
    Write-Host '[PASS] 密码前拦截未安装、无效版本、发布页和下载错误，显示手动下载提示并清理缓存'
    foreach ($pin in $pins) {
        if ($pin.Name -ne 'VC_redist.x64.exe') { Write-Fixture "$cache\$($pin.Name)" $pin.Name }
    }
    $sim.GitHub=$null
    $sim.Version='9.8.7'
    $stableName = 'Clash.Verge_9.8.7_x64-setup.exe'
    $toolsInstaller = Join-Path (Split-Path -Parent $kit) $stableName
    Write-Fixture "$cache\$stableName" '缓存文件'
    Write-Fixture $toolsInstaller ''
    Invoke-ExportCopy $out ([regex]::Escape($toolsInstaller)+'.*空文件') $null
    Assert-SetupTest (-not $events.Count) 'tools 安装程序为空时仍提示密码或下载'
    Write-Fixture $toolsInstaller '手动放入'
    $sim.DifferentPasswords=$true
    Invoke-ExportCopy $out '密码' $null
    Assert-SetupTest (($events -join ',') -eq '密码,密码') '未确认两次密码'
    $sim.DifferentPasswords=$false
    Invoke-ExportCopy $out '8' (ConvertTo-SecureString '1234567' -AsPlainText -Force)
    $sim.InvalidSignature='PowerShell-7.6.11-win-x64.msi'
    Invoke-ExportCopy $out '签名'
    $sim.InvalidSignature=$null
    $sim.BadHash=$true
    Invoke-ExportCopy $out 'SHA|校验|摘要'
    Assert-SetupTest (($events -join ',') -eq '下载') '未复验下载结果'
    $sim.BadHash=$false
    Invoke-ExportCopy "$work\本地包"
    Assert-SetupTest (($events -join ',') -eq '下载' -and
        [IO.File]::ReadAllText("$work\本地包\app\packages\$stableName") -ceq '手动放入') '未优先使用 tools 下的同版本安装程序'
    $sim.Version='9.8.7-rc-1'
    $hyphenName='Clash.Verge_9.8.7-rc-1_x64-setup.exe'
    Write-Fixture "$kit\..\$hyphenName" $hyphenName
    Invoke-ExportCopy "$work\连字符包"
    Assert-SetupTest (-not $events.Count -and [IO.File]::Exists("$work\连字符包\app\packages\$hyphenName")) '未打包带连字符的预发布版'
    $sim.Version=$testVersion
    $sim.GitHub='正常'
    Invoke-ExportCopy "$work\下载包"
    Assert-SetupTest (($events -join ',') -eq '查询,下载Clash' -and
        (Get-FileHash -LiteralPath "$cache\$testInstaller").Hash -eq $testHash -and
        (Get-FileHash -LiteralPath "$work\下载包\app\packages\$testInstaller").Hash -eq $testHash) '查询、下载或缓存有误'
    Write-Fixture "$cache\$testInstaller" ''
    Invoke-ExportCopy "$work\修复缓存包"
    Assert-SetupTest (($events -join ',') -eq '查询,下载Clash' -and
        (Get-FileHash -LiteralPath "$cache\$testInstaller").Hash -eq $testHash) '未重新下载并替换空缓存文件'
    Write-Host '[PASS] 拦截 tools 空文件，修复空缓存，支持预发布标识符中的连字符'
    $sim.GitHub=$null
    $open = [IO.File]::Open("$dataDir\cache.db",'Open','ReadWrite','ReadWrite, Delete')
    try { Invoke-ExportCopy "$out\" } finally { $open.Dispose() }
    Assert-SetupTest (-not $events.Count -and (Get-FileHash -LiteralPath "$appDir\packages\$testInstaller").Hash -eq $testHash) '未从缓存直接打包'
    $manifestPath = "$appDir\manifest.json"
    $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
    $record = $manifest.clash
    $listed = $manifest.files | Where-Object path -CEQ "packages/$testInstaller"
    Assert-SetupTest ($manifest.version -eq 2 -and $record.version -ceq $testVersion -and $record.name -ceq $testInstaller -and
        $record.bytes -eq $testInstaller.Length -and $record.sha256 -eq $testHash -and
        $listed.bytes -eq $record.bytes -and $listed.sha256 -eq $testHash) '预发布版清单不符'
    Write-Host '[PASS] 本地文件优先、经指定上游查找并下载预发布版、复用缓存、核对清单'
    Write-Host '[PASS] 拒绝密码不同、密码过短和签名无效，支持目录末尾反斜杠'
    Write-Host '[PASS] 拒绝 Git 目录、控制器不可用、下载哈希不符，失败无残留'
    foreach ($f in Get-ChildItem -LiteralPath $out -Force -Recurse) {
        Assert-SetupTest (-not $f.Name.Contains($sentinel)) '文件名含私密信息'
        if ($f.PSIsContainer) { continue }
        $raw = [IO.File]::ReadAllBytes($f.FullName)
        foreach ($encoding in [Text.Encoding]::UTF8,[Text.Encoding]::Unicode) {
            foreach ($secret in $sentinel,'test-中文-123456') {
                Assert-SetupTest (-not [Convert]::ToHexString($raw).Contains([Convert]::ToHexString($encoding.GetBytes($secret)))) '包内含明文'
            }
        }
    }
    $zipBytes = Unprotect-XqConfig -Bytes ([IO.File]::ReadAllBytes("$appDir\xq-config.enc")) -Password $pass
    $memory = [IO.MemoryStream]::new($zipBytes)
    $zip = [IO.Compression.ZipArchive]::new($memory,'Read')
    try {
        $want = @($allowed | ForEach-Object { "clash-verge/$_" }) + @($restorePaths.Keys) + @('app-config.json','selections.json')
        $diff = Compare-Object ($want | Sort-Object) ($zip.Entries.FullName | Sort-Object) -CaseSensitive
        if ($diff) { throw "配置文件清单错误 $diff" }
        foreach ($entry in 'selections.json','app-config.json') {
            $reader = [IO.StreamReader]::new($zip.GetEntry($entry).Open())
            try { $json = $reader.ReadToEnd() | ConvertFrom-Json } finally { $reader.Dispose() }
            if ($entry -eq 'selections.json') {
                Assert-SetupTest ($json.'组 / A' -ceq $sentinel -and -not $json.'自动') '未按 Selector 导出'
            } else {
                Assert-SetupTest ($json.excludes[2] -ceq "$($env:USERPROFILE)b\test.exe") '错误替换了同前缀的其他用户目录'
                Assert-SetupTest ($json.proxies[0].appNames[0] -ceq '%LOCALAPPDATA%\xq-wintun\xq-tun-run.exe' -and
                    $json.proxies[0].appNames[1] -ceq '%APPDATA%\App.exe' -and $json.excludes[0] -ceq '%USERPROFILE%\test.exe') '路径标记错误'
            }
        }
    } finally { $zip.Dispose(); $memory.Dispose() }
    Write-Host '[PASS] 白名单、路径标记、节点选择、明文扫描'
    foreach ($cmd in "$kit\导出安装包.cmd","$out\一键安装.cmd") {
        $bytes = [IO.File]::ReadAllBytes($cmd)
        $batch = [Text.Encoding]::ASCII.GetString($bytes)
        Assert-SetupTest (-not ($bytes -gt 127) -and $batch -notmatch '(?<!\r)\n|\r(?!\n)' -and $batch.Contains([Environment]::NewLine)) '批处理格式错误'
        $targets = if ($cmd.StartsWith($kit)) { 'export.ps1' } else { 'app\setup.ps1','app\packages\PowerShell-7.6.11-win-x64.msi' }
        foreach ($target in $targets) {
            Assert-SetupTest ($batch.Contains([IO.Path]::GetFileName($target)) -and
                [IO.File]::Exists((Join-Path (Split-Path -Parent $cmd) $target))) "批处理入口缺少 $target"
        }
    }
    Test-SetupBatch
    Write-Host '[PASS] 批处理 ASCII、CRLF、目标文件和特殊路径下的 MSI 校验'

    Use-TestComputer '新用户'
    Write-Fixture "$profileDir\xq_local.ps1" '$script:localLoaded = "新用户"'
    $empty = Get-TestSnapshot
    Write-Fixture "$appDir\desktop.ini" '系统文件'
    Invoke-SetupCopy 0 @{Check=$true}
    Assert-SetupTest (-not $events.Count -and (Get-TestSnapshot) -eq $empty -and
        -not [IO.Directory]::Exists("$env:LOCALAPPDATA\xq-setup")) '预览修改了系统'
    & {
        $copy = Join-Path $work '缺路由表包'
        Copy-Item -LiteralPath $out -Destination $copy -Recurse
        $appDir = Join-Path $copy 'app'
        $encPath = "$appDir\xq-config.enc"
        $zipBytes = Unprotect-XqConfig -Bytes ([IO.File]::ReadAllBytes($encPath)) -Password $pass
        $memory = [IO.MemoryStream]::new()
        try {
            $memory.Write($zipBytes, 0, $zipBytes.Length)
            $memory.Position = 0
            $zip = [IO.Compression.ZipArchive]::new($memory,'Update',$true)
            try { $zip.GetEntry('routes.json').Delete() } finally { $zip.Dispose() }
            $encrypted = Protect-XqConfig -Bytes $memory.ToArray() -Password $pass
        } finally { $memory.Dispose() }
        [IO.File]::WriteAllBytes($encPath, $encrypted)
        $manifestPath = "$appDir\manifest.json"
        $manifest = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
        $entry = $manifest.files | Where-Object path -CEQ 'xq-config.enc'
        $entry.bytes = $encrypted.Length
        $entry.sha256 = (Get-FileHash -LiteralPath $encPath).Hash
        Write-Fixture $manifestPath ($manifest | ConvertTo-Json -Depth 5)
        Invoke-SetupCopy 1 @{Check=$true} '包内配置无效'
    }
    Invoke-SetupCopy 1 @{Password=$null} '密码'
    Assert-SetupTest (-not $sim.Unblocked -and ($events -join ',') -eq '密码,密码,密码') '密码重试或只读检查不符'
    $controlFile = "$appDir\xq-wintun\xq-tun-run.cs"
    $before = [IO.File]::ReadAllBytes($controlFile)
    [IO.File]::AppendAllText($controlFile,'!')
    Invoke-SetupCopy 1 @{Password=$null} '校验|清单|manifest'
    Assert-SetupTest (-not $sim.Unblocked -and -not $events.Count) '清单校验前提示密码或解除锁定'
    [IO.File]::Delete($controlFile)
    Invoke-SetupCopy 1 @{Check=$true} 'xq-tun-run\.cs.*隔离'
    [IO.File]::WriteAllBytes($controlFile,$before)

    $manifestBytes = [IO.File]::ReadAllBytes($manifestPath)
    $clashFile = "$appDir\packages\$testInstaller"
    try {
        foreach ($invalid in 1,'2') {
            $changed = [Text.Encoding]::UTF8.GetString($manifestBytes) | ConvertFrom-Json
            $changed.version = $invalid
            Write-Fixture $manifestPath ($changed | ConvertTo-Json -Depth 5)
            Invoke-SetupCopy 1 @{Password=$null} 'manifest\.json 版本不符'
            Assert-SetupTest (-not $events.Count) "清单版本无效时仍提示密码 $invalid"
        }
        foreach ($invalid in $badVersions) {
            $changed = [Text.Encoding]::UTF8.GetString($manifestBytes) | ConvertFrom-Json
            $changed.clash.version = $invalid
            $changed.clash.name = $testInstaller.Replace($testVersion,$invalid)
            ($changed.files | Where-Object path -eq "packages/$testInstaller").path = "packages/$($changed.clash.name)"
            Write-Fixture $manifestPath ($changed | ConvertTo-Json -Depth 5)
            Invoke-SetupCopy 1 @{Password=$null} '缺少有效的 Clash Verge 安装程序记录'
            Assert-SetupTest (-not $events.Count) "清单中有无效的 Clash Verge 版本时仍提示密码 $invalid"
        }
        foreach ($change in @(
            { $changed.PSObject.Properties.Remove('clash') }
            { $changed.clash = @($changed.clash) }
            { $changed.clash.name = "../$testInstaller" }
            { $changed.clash.version = '9.8.7' }
            { $changed.clash.bytes = 0 }
            { $changed.clash.bytes = 1.5 }
            { $changed.clash.bytes = [string]$record.bytes }
            { $changed.clash.bytes++ }
            { $changed.clash.sha256 = 'z' * 64 }
            { $changed.clash.sha256 = '0' * 64 }
            { ($changed.files | Where-Object path -eq "packages/$testInstaller").path = "Packages/$testInstaller" }
            { ($changed.files | Where-Object path -eq "packages/$testInstaller").bytes = [string]$record.bytes }
            { $changed.files = @($changed.files | Where-Object path -ne "packages/$testInstaller") }
        )) {
            $changed = [Text.Encoding]::UTF8.GetString($manifestBytes) | ConvertFrom-Json
            & $change
            Write-Fixture $manifestPath ($changed | ConvertTo-Json -Depth 5)
            Invoke-SetupCopy 1 @{Password=$null} 'Clash Verge'
            Assert-SetupTest (-not $events.Count) "清单无效时仍提示密码 $change"
        }
    } finally { [IO.File]::WriteAllBytes($manifestPath,$manifestBytes) }
    try {
        Write-Fixture $clashFile $testInstaller.ToLowerInvariant()
        Invoke-SetupCopy 1 @{Check=$true} 'Clash\.Verge_.*清单不符'
        [IO.File]::Delete($clashFile)
        Invoke-SetupCopy 1 @{Check=$true} '缺少 packages/Clash\.Verge_'
    } finally { Write-Fixture $clashFile $testInstaller }
    Write-Host '[PASS] 拒绝缺失或无效的 Clash Verge 记录、文件列表不符和安装程序损坏或丢失'
    $vcFile = "$appDir\packages\VC_redist.x64.exe"
    $vcBytes = [IO.File]::ReadAllBytes($vcFile)
    try {
        # 同长度的假文件，清单中的哈希也随之更新。
        Write-Fixture $vcFile 'XC_redist.x64.exe'
        $changed = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json
        ($changed.files | Where-Object path -eq 'packages/VC_redist.x64.exe').sha256 = (Get-FileHash -LiteralPath $vcFile).Hash
        Write-Fixture $manifestPath ($changed | ConvertTo-Json -Depth 5)
        Invoke-SetupCopy 1 @{Check=$true} 'VC_redist\.x64\.exe'
    } finally {
        [IO.File]::WriteAllBytes($vcFile,$vcBytes)
        [IO.File]::WriteAllBytes($manifestPath,$manifestBytes)
    }
    Write-Host '[PASS] 忽略额外文件，指出缺失的文件，清单和安装程序一起改动仍能发现'
    $sim.InvalidSignature='Windows.Packet.Filter.3.6.2.1.x64.msi'
    foreach ($checkOnly in $true,$false) {
        Invoke-SetupCopy 1 @{Check=$checkOnly} '根证书'
        Assert-SetupTest (-not $sim.Unblocked -and -not $events.Count -and (Get-TestSnapshot) -eq $empty -and
            -not [IO.Directory]::Exists("$env:LOCALAPPDATA\xq-setup")) '签名失败时仍有改动'
    }
    $sim.InvalidSignature=$null
    $sim.BusyProgram='mihomo'
    $sim.Busy=4097
    Invoke-SetupCopy 1 @{} '4097.*mihomo'
    Assert-SetupTest (-not $sim.Unblocked -and -not $events.Count) '其他程序占用端口时仍有改动'
    $sim.BusyProgram='other-app'
    $sim.Busy=$null
    foreach ($case in @(
        @{Field='Sac';Value=1;Text='智能应用控制|Smart App Control'}
        @{Field='Launcher';Value='xq-tun-run';Text='\[TUN\]'}
        @{Field='Launcher';Value='xq-tun-run-18201';Text='\[TUN\]'}
        @{Field='Busy';Value=4097;Text='4097.*other-app|other-app.*4097'}
        @{Field='Busy';Value=18201;Text='18201.*other-app|other-app.*18201'}
    )) {
        $sim[$case.Field]=$case.Value
        Invoke-SetupCopy 1 @{} $case.Text
        Assert-SetupTest (-not $sim.Unblocked -and -not $events.Count -and (Get-TestSnapshot) -eq $empty) '阻断前发生了修改'
        $sim.Remove($case.Field)
    }
    Write-Host '[PASS] 预览、密码重试、清单篡改、智能应用控制、跨会话启动壳及主端口、路由端口占用'
    $adminBytes = [IO.File]::ReadAllBytes("$appDir\setup-admin.ps1")
    $sim.ChangeAdmin = $true
    try {
        Invoke-SetupCopy 1 @{} 'setup-admin\.ps1'
        Assert-SetupTest (($events -join ',') -eq '提权1' -and (Get-TestSnapshot) -eq $empty) '执行了已被改动的提权脚本'
    } finally {
        $sim.ChangeAdmin = $false
        [IO.File]::WriteAllBytes("$appDir\setup-admin.ps1",$adminBytes)
    }
    $sim.ChangeInstaller=$true
    try {
        Invoke-SetupCopy 1 @{} '复验|校验'
        Assert-SetupTest (($events -join ',') -eq '提权1' -and (Get-TestSnapshot) -eq $empty) '运行了提权期间被改动的安装程序'
    } finally {
        $sim.ChangeInstaller=$false
        [IO.File]::WriteAllBytes($vcFile,$vcBytes)
    }
    Write-Host '[PASS] 签名无效、提权期间脚本或安装程序改变时停止'
    $sim.Busy=16880
    $sim.NotReady=$true
    $sim.WaitUdp=$true
    $started = [datetime]::UtcNow
    Invoke-SetupCopy 0
    $expectedOrder="提权1,VC_redist.x64.exe,$testInstaller,启动,选节点,提权2,托盘,验收"
    Assert-SetupTest (($events -join ',') -eq $expectedOrder) "安装顺序错误 $events"
    Assert-SetupOutput '安装 Clash Verge 9\.8\.7-rc'
    Assert-SetupOutput '(?m)^\s*Clash Verge\s+9\.8\.7-rc\s*$'
    Assert-SetupTest ($sim.Unblocked -and (Test-XqProxiFyreConfig).Valid -and $sim.Node -ceq $sentinel -and $sim.Probe4097 -and $sim.Probe18201) '校验、端口或节点恢复失败'
    Assert-SetupTest (-not [IO.Directory]::Exists($sim.Stage)) '安装程序未清理'
    foreach ($port in 18201,16880) {
        Assert-SetupTest ([IO.File]::ReadAllText((Get-XqRouteLauncherPath -Port $port -BaseLauncherPath "$tunDir\xq-tun-run.exe")) -eq '启动壳') '启动壳副本错误'
    }
    foreach ($file in $allowed) {
        Assert-SetupTest ((Get-FileHash -LiteralPath "$dataDir\$file").Hash -eq (Get-FileHash -LiteralPath "$oldData\$file").Hash) "Clash Verge 文件不同 $file"
        if ($file -match '\.(dat|mmdb)$') {
            Assert-SetupTest ([IO.File]::GetLastWriteTimeUtc("$dataDir\$file") -ge $started) "$file 未使用本次安装的时间"
        }
    }
    $profileName = 'Microsoft.PowerShell_profile.ps1'
    foreach ($file in $restorePaths.Keys | Where-Object { $_ -ne $profileName }) {
        Assert-SetupTest ((Get-FileHash -LiteralPath $restorePaths[$file]).Hash -eq (Get-FileHash -LiteralPath $oldPaths[$file]).Hash) "用户文件不同 $file"
    }
    # 旧 $PROFILE 不加载 xq_local.ps1，导出时按原编码补上。目标电脑自己的 xq_local.ps1 不被覆盖，还原后仍能加载
    $restoredProfile = [IO.File]::ReadAllText($restorePaths[$profileName])
    . $restorePaths[$profileName]
    Assert-SetupTest ($restoredProfile.StartsWith([IO.File]::ReadAllText($oldPaths[$profileName]) + "`n") -and
        -not $restoredProfile.Contains([char]0) -and ([IO.File]::ReadAllBytes($restorePaths[$profileName])[0..1] -join ',') -eq '255,254' -and
        $localLoaded -eq '新用户') '还原后的 $PROFILE 没有加载本机的 xq_local.ps1，或改变了编码'
    # 没有 xq_local.ps1 的电脑上，补上的加载语句不能报错
    $localText = [IO.File]::ReadAllText("$profileDir\xq_local.ps1")
    [IO.File]::Delete("$profileDir\xq_local.ps1")
    . $restorePaths[$profileName]
    Write-Fixture "$profileDir\xq_local.ps1" $localText
    # 数字签名或命名块之后追加语句会让整份文件无法解析，只能原样导出并提示
    $addLoader = [Management.Automation.Language.Parser]::ParseFile("$kit\export.ps1",[ref]$null,[ref]$null).Find({
        param($node)
        $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Add-XqLocalLoader'
    },$false)
    . ([scriptblock]::Create($addLoader.Extent.Text))
    # 只在函数里提到不算启动时加载
    $bytes = [Text.Encoding]::UTF8.GetBytes('function reload { . "$PSScriptRoot\xq_local.ps1" }')
    Assert-SetupTest ((Add-XqLocalLoader $bytes).Length -gt $bytes.Length) '函数体里的加载语句被当成启动时加载'
    foreach ($text in "'a'`n# SIG # Begin signature block`n# MII=`n# SIG # End signature block`n", "process { 'a' }`n") {
        $bytes = [Text.Encoding]::UTF8.GetBytes($text)
        $result = @(Add-XqLocalLoader $bytes 3>&1)
        Assert-SetupTest ($result.Count -eq 2 -and $result[0] -is [Management.Automation.WarningRecord] -and
            [Linq.Enumerable]::SequenceEqual([byte[]]$result[1], $bytes)) "无法追加加载语句时应原样导出: $text"
    }
    $logs = @(Get-ChildItem -LiteralPath "$env:LOCALAPPDATA\xq-setup" -Filter 'setup-*.log')
    Assert-SetupTest ($logs.Count -gt 0 -and -not ($logs | Select-String -SimpleMatch $sentinel)) '日志缺失或泄露配置'
    Assert-SetupOutput '检查模拟安装环境'
    Assert-SetupOutput '托盘可能随窗口关闭'
    Assert-SetupOutput '路由槽位已是最新'
    Assert-SetupOutput '端到端保护自检\s*[:：]\s*PASS'
    Assert-SetupTest ($sim.Screen -notmatch '未能确认公网|联网后请') '把路径中的 skip 当成验证结果'
    Write-Host '[PASS] 跨用户安装、两次模拟提权、恢复内容、端口、节点、托盘和启动壳'
    # 只加载版本比较函数，双向核对同一数字版本下的优先级。
    $setupAst = [Management.Automation.Language.Parser]::ParseFile("$appDir\setup.ps1",[ref]$null,[ref]$null)
    $compare = $setupAst.Find({
        param($node)
        $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Test-XqClashInstallNeeded'
    },$false)
    . ([scriptblock]::Create($compare.Extent.Text))
    $orderedVersions = @('9.8.7-1','9.8.7-alpha','9.8.7-beta.11','9.8.7-rc','9.8.7-rc.1','9.8.7-rc.2','9.8.7-rc.10','9.8.7')
    for ($i = 1; $i -lt $orderedVersions.Count; $i++) {
        $older, $newer = $orderedVersions[$i-1], $orderedVersions[$i]
        Assert-SetupTest ((Test-XqClashInstallNeeded $older $newer) -and
            -not (Test-XqClashInstallNeeded $newer $older)) "版本顺序错误 $older 与 $newer"
    }
    Assert-SetupTest (Test-XqClashInstallNeeded '9.8.7-beta.11' '9.8.7-rc.1') '未升级 beta.11 到 rc.1'
    Write-Host '[PASS] 同一数字版本下按预发布标识符逐段判断升级和保留'
    foreach ($case in @(
        @{Version='9.8.6'; Plan='安装 Clash Verge 9\.8\.7-rc'}
        @{Version='9.8.7-alpha'; Plan='安装 Clash Verge 9\.8\.7-rc'}
        @{Version='9.8.7-beta.1'; Plan='安装 Clash Verge 9\.8\.7-rc'}
        foreach ($invalid in 'v9.8.7','9.8.7rc1','9999999999.0.0') {
            @{Version=$invalid; Plan='安装 Clash Verge 9\.8\.7-rc'}
        }
        @{Version='9.8.7-rc'; Plan='保留 Clash Verge 9\.8\.7-rc'}
        @{Version='9.8.7-RC'; Plan='保留 Clash Verge 9\.8\.7-RC'}
        @{Version='9.8.7'; Plan='(?m)保留 Clash Verge 9\.8\.7\s*$'}
        @{Version='9.8.10-alpha'; Plan='保留 Clash Verge 9\.8\.10-alpha'}
    )) {
        $sim.Version = $case.Version
        Invoke-SetupCopy 0 @{Check=$true} $case.Plan
    }
    & {
        $appDir = "$work\本地包\app"
        $sim.Version = $testVersion
        Invoke-SetupCopy 0 @{Check=$true} '(?m)安装 Clash Verge 9\.8\.7\s*$'
        $sim.Version = '9.8.7'
        Invoke-SetupCopy 0 @{Check=$true} '(?m)保留 Clash Verge 9\.8\.7\s*$'
    }
    foreach ($oldVersion in '9.8.6-rc','9.8.7-beta.1') {
        $sim.Version = $sim.InstalledVersion = $oldVersion
        Invoke-SetupCopy 1 @{} 'Clash Verge 安装失败'
        Assert-SetupTest (($events -join ',') -eq "提权1,$testInstaller" -and $sim.Version -eq $oldVersion) "安装后仍是 $oldVersion 却继续安装"
    }
    $sim.Remove('InstalledVersion')
    Invoke-SetupCopy 0
    Assert-SetupTest ($events.Contains($testInstaller) -and $sim.Version -ceq $testVersion -and $events.Contains('验收')) '未从 beta.1 升级到 rc'
    Write-Host '[PASS] 完整版本显示、异常版本修复、提权后拦截版本未变并可重试升级'
    Write-Fixture "$dataDir\config.yaml" '运行后重写'
    Write-Fixture "$dataDir\profiles\user.yaml.bak" '备份'
    $sim.Version='9.9.0-alpha'
    $sim.Node='自选'
    $sim.Verify='FAIL'
    $previous=Get-TestSnapshot
    Invoke-SetupCopy 0
    Assert-SetupTest (($events -join ',') -eq '提权2,托盘,验收' -and $sim.Node -eq '自选' -and $sim.Version -eq '9.9.0-alpha' -and
        (Get-TestSnapshot) -eq $previous) "重跑覆盖配置或节点 $events"
    Assert-SetupOutput '端到端保护自检\s*[:：]\s*FAIL'
    Assert-SetupOutput '未能确认公网|联网后请'
    Write-Host '[PASS] 重跑保留自选节点，不重复提权恢复，不产生备份'

    $sim.Verify='PASS'
    $sim.Version = '9.8.6'
    $sim.InstalledVersion = "$testVersion+autobuild"
    $sim.OldDll = 'vcruntime140_1.dll'
    Invoke-SetupCopy 0
    Assert-SetupTest ($events.Contains('VC_redist.x64.exe') -and $events.Contains($testInstaller)) '未升级旧 DLL 或旧 Clash Verge'
    Assert-SetupOutput '(?m)^\s*Clash Verge\s+9\.8\.7-rc\+autobuild\s*$'
    Invoke-SetupCopy 0 @{Check=$true} '保留 Clash Verge 9\.8\.7-rc\+autobuild'
    $sim.Remove('InstalledVersion')
    [IO.File]::Delete("$($sim.VergeDir)\clash-verge.exe")
    Invoke-SetupCopy 0
    Assert-SetupTest ($events.Contains($testInstaller) -and -not $events.Contains('VC_redist.x64.exe')) '未修复残缺安装'
    Write-Host '[PASS] 检查旧运行库、带后缀的版本和缺失程序'

    $sim.TryDownload=$true
    Invoke-SetupCopy 1 @{} '安装文件|下载'
    Assert-SetupTest (($events -join ',') -eq '请求下载') '未拦截安装阶段的下载'
    $sim.TryDownload=$false
    $sim.InstallError=$true
    Invoke-SetupCopy 1 @{} '重启'
    Assert-SetupOutput '原因：.*WinpkFilter MSI 安装失败: 1603'
    $sim.InstallError=$false
    $sim.LostService=$true
    Invoke-SetupCopy 1 @{} '\[失败\].*服务'
    Assert-SetupTest (-not $events.Contains('验收')) '服务停止后仍执行公网检查'
    Write-Host '[PASS] 安装阶段禁止下载，报错写入日志，服务异常时验收失败'

    # 旧文件已存在，安装环境无需升级。锁冲突时不应停服务或写入配置。
    $sim.LostService=$false
    $sim.Service='Running'
    Write-Fixture $configFile '旧内容'
    $snapshot = Get-TestSnapshot
    $gate = [hashtable]::Synchronized(@{})
    $other = [powershell]::Create().AddScript({
        param($Name, $Gate)
        $lock = [Threading.Mutex]::new($true,$Name)
        try {
            $Gate.Ready = $true
            $end = [Environment]::TickCount64 + 15000
            while (-not $Gate.Done -and [Environment]::TickCount64 -lt $end) { Start-Sleep -Milliseconds 20 }
        } finally { $lock.ReleaseMutex(); $lock.Dispose() }
    }).AddArgument($mutex).AddArgument($gate)
    try {
        $pending = $other.BeginInvoke()
        while (-not $gate.Ready -and -not $pending.IsCompleted) { Start-Sleep -Milliseconds 20 }
        Assert-SetupTest $gate.Ready '未取得测试锁'
        Invoke-SetupCopy 1 @{Yes=$true} '配置正在|配置锁'
        Assert-SetupTest (($events -join ',') -eq '提权1' -and (Get-TestSnapshot) -eq $snapshot) '锁冲突未拦截写入'
    } finally {
        $gate.Done=$true
        $null = $other.EndInvoke($pending)
        $other.Dispose()
    }
    $sim.ChangeConfig=$true
    Invoke-SetupCopy 1 @{Yes=$true} '配置已改变'
    Assert-SetupTest (($events -join ',') -eq '提权1' -and [IO.File]::ReadAllText($configFile) -eq '提权时修改') '覆盖了并发写入'
    Write-Host '[PASS] 配置锁已占用或提权等待期间配置改变时保留原文件'

    Use-TestComputer '已有配置'
    foreach ($path in @($restorePaths.Values)+@($configFile,"$dataDir\profiles\user.yaml")) { Write-Fixture $path '旧内容' }
    $previous=Get-TestSnapshot
    Invoke-SetupCopy 0
    Assert-SetupTest (-not $sim.Unblocked -and ($events -join ',') -eq '确认' -and (Get-TestSnapshot) -eq $previous) '拒绝后仍有改动'
    $sim.Answer='y'
    $sim.Service='Running'
    $sim.Processes=@('clash-verge','verge-mihomo','mihomo')
    Invoke-SetupCopy 0
    Assert-SetupTest (($sim.Processes -join ',') -eq 'mihomo') '未准确关闭 Clash Verge 及其内核'
    Assert-SetupTest (@($events | Where-Object { $_ -eq '确认' }).Count -eq 1 -and $events.Contains('停服务')) '确认或停止服务次数错误'
    foreach ($path in @($restorePaths.Values)+@($configFile,$dataDir)) {
        $bak = @(Get-ChildItem -LiteralPath (Split-Path -Parent $path) -Filter ((Split-Path -Leaf $path)+'.bak-*'))
        Assert-SetupTest ($bak.Count -eq 1) "备份数错误 $path"
        $saved = if ($path -eq $dataDir) { Join-Path $bak[0].FullName 'profiles\user.yaml' } else { $bak[0].FullName }
        Assert-SetupTest ([IO.File]::ReadAllText($saved) -eq '旧内容') "备份内容错误 $path"
    }
    Write-Host '[PASS] 拒绝时无修改，接受后备份原内容'

    Write-Fixture "$dataDir\profiles\user.yaml" '应恢复此目录'
    $snapshot = Get-TestSnapshot
    $sim.Online=$false
    $sim.FailMove=$true
    Invoke-SetupCopy 1 @{Yes=$true} '模拟目录提交失败'
    Assert-SetupTest (($events -join ',') -eq '目录提交失败' -and (Get-TestSnapshot) -eq $snapshot) '目录提交失败后未回滚'
    Write-Host '[PASS] 第二次目录移动失败后恢复整个旧目录'

    Use-TestComputer '重试'
    foreach ($field in 'VcCode','VergeCode') {
        $saved = $sim[$field]
        $sim[$field]=1603
        Invoke-SetupCopy 1 @{Yes=$true} '1603'
        Assert-SetupTest (-not [IO.Directory]::Exists($dataDir) -and -not [IO.Directory]::Exists($sim.Stage)) '安装失败后仍写入配置或未清理'
        $sim[$field]=$saved
    }
    $sim.FailStart=$true
    Invoke-SetupCopy 1 @{} 'Clash Verge|控制器'
    Assert-SetupTest (($events -join ',') -eq "提权1,$testInstaller,启动") '启动失败后未停止'
    $sim.FailStart=$false
    Invoke-SetupCopy 0
    Assert-SetupTest (($events -join ',') -eq '启动,选节点,提权2,托盘,验收') '重试未完成后续步骤'
    Write-Host '[PASS] 运行库和 Clash Verge 安装失败安全停止，启动失败可接续恢复'

    # Core file missing self-heal, cross-session/Service Mode port conflict, cross-account admin guard, in-memory -Check, strict mode & single-port matrix
    [IO.File]::Delete("$dataDir\verge.yaml")
    Invoke-SetupCopy 0 @{Check=$true} '还原 Clash Verge 数据目录'
    Write-Fixture "$dataDir\verge.yaml" "$sentinel-verge.yaml"

    $sim.Online = $true
    $sim.MihomoSession = [Diagnostics.Process]::GetCurrentProcess().SessionId + 1
    Invoke-SetupCopy 1 @{Check=$true} '服务模式|其他会话'
    $sim.Remove('MihomoSession')

    # -Check must parse routes.json purely in memory without writing any temporary file to %TEMP%
    $tempBlocker = Join-Path $work 'temp-is-a-file-blocker'
    Write-Fixture $tempBlocker 'no-temp-writes'
    $savedTemp = $env:TEMP; $savedTmp = $env:TMP
    try {
        $env:TEMP = $env:TMP = $tempBlocker
        Invoke-SetupCopy 0 @{Check=$true}
    } finally {
        $env:TEMP = $savedTemp; $env:TMP = $savedTmp
    }

    # Desktop session SID lookup & cross-account administrator guard
    $sidA = [Security.Principal.SecurityIdentifier]::new('S-1-5-21-111-222-333-1001')
    $sidB = [Security.Principal.SecurityIdentifier]::new('S-1-5-21-111-222-333-500')
    if ([Diagnostics.Process]::GetCurrentProcess().SessionId -ne 0) {
        Assert-SetupTest ((Get-XqDesktopSessionUserSid) -is [Security.Principal.SecurityIdentifier]) '未取得桌面用户 SID'
        $crossErr = try { Assert-XqSameDesktopUser -IsAdmin $true -CurrentSid $sidB; '' } catch { $_.Exception.Message }
        Assert-SetupTest ($crossErr -match '其他管理员账户') "未通过桌面用户查询拦截跨账户管理员: $crossErr"
    }
    Assert-XqSameDesktopUser -IsAdmin $false -CurrentSid $sidB -DesktopSid $sidA
    Assert-XqSameDesktopUser -IsAdmin $true -CurrentSid $sidA -DesktopSid $sidA
    $crossErr = try { Assert-XqSameDesktopUser -IsAdmin $true -CurrentSid $sidB -DesktopSid $sidA; '' } catch { $_.Exception.Message }
    Assert-SetupTest ($crossErr -match '其他管理员账户') "跨账户管理员未拦截: $crossErr"

    & {
        Set-StrictMode -Version Latest
        $slashUser = $env:USERPROFILE.Replace('\', '/')
        $strictCfg = [pscustomobject]@{
            bypassLan = $true
            proxies   = @([pscustomobject]@{ appNames = @("$slashUser/tool.exe") })
        }
        $converted = Convert-XqConfigPaths $strictCfg
        Assert-SetupTest ($converted.proxies[0].appNames[0] -ceq '%USERPROFILE%/tool.exe') 'StrictMode 或正斜杠路径标记失败'
        $routeDirRaw = [Text.Encoding]::UTF8.GetBytes(('{"controller":{"clashVergeDataDir":' + ("$env:APPDATA\custom-cv" | ConvertTo-Json) + '}}'))
        $tokenizedRoute = [Text.Encoding]::UTF8.GetString((Convert-XqRoutesBytes -Bytes $routeDirRaw)) | ConvertFrom-Json
        Assert-SetupTest ($tokenizedRoute.controller.clashVergeDataDir -ceq '%APPDATA%\custom-cv') 'routes.json clashVergeDataDir 未做路径标记转换'
        Invoke-SetupCopy 0 @{Check=$true}
        # Protect export.ps1 Set-StrictMode -Off (missing asset.digest property under strict mode)
        $sim.GitHub = '无摘要'
        $sim.Version = $testVersion
        $strictFailParent = Join-Path $work '空父目录-严格'
        $null = [IO.Directory]::CreateDirectory($strictFailParent)
        [IO.File]::Delete("$cache\$testInstaller")
        try { Invoke-ExportCopy (Join-Path $strictFailParent '严格模式失败') '未公布有效的 SHA-256' $null }
        finally {
            $sim.GitHub = $null
            Write-Fixture "$cache\$testInstaller" $testInstaller
        }
        # Protect setup-admin.ps1 Set-StrictMode -Off ($svc is $null when ProxiFyreService is not yet installed)
        $savedSvc = $sim.Service
        $adminSrc = Join-Path $work 'strict-admin-cfg.json'
        $adminBytes = [Text.Encoding]::UTF8.GetBytes('{"bypassLan":true}')
        [IO.File]::WriteAllBytes($adminSrc, $adminBytes)
        $adminHashVal = [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($adminBytes))
        $curOrigHash = if ([IO.File]::Exists($configFile)) { (Get-FileHash -LiteralPath $configFile).Hash } else { 'Missing' }
        try {
            $sim.Service = $null
            & "$appDir\setup-admin.ps1" -ConfigSource $adminSrc -ConfigHash $adminHashVal -OriginalHash $curOrigHash -Stamp 'strict'
        } finally {
            $sim.Service = $savedSvc
            Remove-Item -LiteralPath $adminSrc -Force -ErrorAction SilentlyContinue
        }
    }

    Use-TestComputer '单端口源机'
    $sim.Version = $testVersion
    Write-Fixture "$($sim.VergeDir)\clash-verge.exe" '测试程序'
    $sim.Online = $true
    $sim.Node = $sentinel
    foreach ($file in 'verge.yaml','config.yaml','profiles.yaml','profiles/user.yaml') {
        Write-Fixture "$dataDir\$file" "$sentinel-$file"
    }
    Write-Fixture "$tunDir\xq-tun-run.exe" '已安装'
    $singleCfg = [ordered]@{
        bypassLan = $true
        proxies   = @([ordered]@{
            appNames                 = @("$tunDir\xq-tun-run.exe")
            includeChildren          = $true
            socks5ProxyEndpoint      = '127.0.0.1:4097'
            supportedProtocols       = @('TCP','UDP')
            supportedAddressFamilies = @('IPv4')
        })
    }
    # Managed slots in app-config.json without routes.json must be rejected on export
    Write-Fixture $configFile (Merge-XqProxiFyreRouteSlots ($singleCfg | ConvertTo-Json -Depth 6) (Get-XqDefaultRoutesConfig) "$tunDir\xq-tun-run.exe")
    $noRoutesFailParent = Join-Path $work '空父目录-缺路由'
    $null = [IO.Directory]::CreateDirectory($noRoutesFailParent)
    Invoke-ExportCopy (Join-Path $noRoutesFailParent '缺路由表失败') 'routes\.json.*xq_wintun route sync-pf'

    # Single-port app-config.json without routes.json
    Write-Fixture $configFile ($singleCfg | ConvertTo-Json -Depth 6)
    $singleOut = Join-Path $work '输出\单端口包'
    $loadsLocal = 'if (Test-Path "$PSScriptRoot\XQ_Local.ps1") { . "$PSScriptRoot\XQ_Local.ps1" }'
    Write-Fixture $restorePaths[$profileName] $loadsLocal
    Invoke-ExportCopy $singleOut

    # xq_wintun route default none writes the default routes when routes.json is missing.
    Save-XqRoutesConfig -RoutesConfig (Get-XqDefaultRoutesConfig) -RoutesPath $restorePaths['routes.json'] -DefaultOnly
    $explicitRoutes = [IO.File]::ReadAllText($restorePaths['routes.json']) | ConvertFrom-Json
    Assert-SetupTest ($explicitRoutes.routes -is [array] -and $explicitRoutes.routes.Count -eq 8) '源机未保存显式默认路由表'
    $explicitOut = Join-Path $work '输出\显式路由单端口包'
    Invoke-ExportCopy $explicitOut

    # Single-port app-config.json WITH controller-only routes.json (implicitRoutes = true)
    Write-Fixture $restorePaths['routes.json'] ('{"controller":{"clashVergeDataDir":' + ("$env:APPDATA\custom-cv" | ConvertTo-Json) + '}}')
    $ctrlOnlyOut = Join-Path $work '输出\精简控制器单端口包'
    Invoke-ExportCopy $ctrlOnlyOut

    Use-TestComputer '单端口新机'
    & {
        $out = $singleOut
        $appDir = "$singleOut\app"
        $expectedNoRoutes = $restorePaths['routes.json']
        $targetProfile = $restorePaths[$profileName]
        $restorePaths = @{}
        Invoke-SetupCopy 0
        Assert-SetupTest ([IO.File]::ReadAllText($targetProfile) -ceq $loadsLocal) '已加载 xq_local.ps1 的 $PROFILE 应原样复制'
        Assert-SetupTest (-not [IO.File]::Exists($expectedNoRoutes) -and (Test-XqProxiFyreConfig).RuleCount -eq 1 -and
            $sim.Screen -notmatch '16880') '无 routes.json 单端口模式不应强塞槽位规则或提示 16880'
    }
    Use-TestComputer '显式路由单端口新机'
    & {
        $out = $explicitOut
        $appDir = "$explicitOut\app"
        $targetRoutesFile = $restorePaths['routes.json']
        $restorePaths = @{}
        Invoke-SetupCopy 0
        $restored = [IO.File]::ReadAllText($targetRoutesFile) | ConvertFrom-Json
        Assert-SetupTest ($restored.routes.Count -eq 8 -and (Test-XqProxiFyreConfig).RuleCount -eq 1 -and
            $sim.Screen -notmatch '16880') '显式默认路由表应恢复，单端口模式不应强塞槽位或提示 16880'
    }
    Use-TestComputer '精简控制器单端口新机'
    & {
        $out = $ctrlOnlyOut
        $appDir = "$ctrlOnlyOut\app"
        $targetRoutesFile = $restorePaths['routes.json']
        $restorePaths = @{}
        Invoke-SetupCopy 0
        $restoredCtrlObj = [IO.File]::ReadAllText($targetRoutesFile) | ConvertFrom-Json
        Assert-SetupTest ($restoredCtrlObj.controller.clashVergeDataDir -ceq "$env:APPDATA\custom-cv" -and
            (Test-XqProxiFyreConfig).RuleCount -eq 1 -and
            $sim.Screen -notmatch '16880') '仅含 controller 的 routes.json 单端口模式不应强塞 8 个槽位或提示 16880'
    }
    Write-Host '[PASS] 严格模式、正斜杠路径、跨账户拦截、内存预检、单端口与精简路由表换机、服务模式占用拦截与核心文件自愈'
} catch {
    Write-Host "[FAIL] $($_.Exception.Message) $($_.ScriptStackTrace)" -ForegroundColor Red
    exit 1
} finally {
    foreach ($key in $original.Keys) { [Environment]::SetEnvironmentVariable($key,$original[$key]) }
    if ([IO.Directory]::Exists($work)) { Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction Stop }
}
