#requires -Version 7.3
# xq_wintun 诊断与更新离线冒烟测试
$ErrorActionPreference = 'Stop'
$scripts = Join-Path (Split-Path -Parent $PSScriptRoot) 'WIKI\WIN_PROXIFYRE\scripts'
$saved = @{}
foreach ($name in 'APPDATA','LOCALAPPDATA','ProgramFiles','XQ_WINTUN_ROUTES_FILE','XQ_WINTUN_MIHOMO_ENDPOINT','XQ_WINTUN_MIHOMO_SECRET','USERNAME','COMPUTERNAME') {
    $saved[$name] = [Environment]::GetEnvironmentVariable($name)
}
$tmp = [IO.Directory]::CreateTempSubdirectory('xq-diag-update-').FullName
try {
    $env:APPDATA = Join-Path $tmp 'AppData'
    $env:LOCALAPPDATA = Join-Path $tmp 'LocalAppData'
    $env:ProgramFiles = Join-Path $tmp 'ProgramFiles'
    $env:XQ_WINTUN_ROUTES_FILE = Join-Path $tmp 'routes.json'
    $env:XQ_WINTUN_MIHOMO_ENDPOINT = $null
    $env:XQ_WINTUN_MIHOMO_SECRET = $null
    $env:USERNAME = 'SeedUser'
    $env:COMPUTERNAME = 'SeedComputer'
    $deploy = Join-Path $env:LOCALAPPDATA 'xq-wintun'
    $installMutexName = 'Global\XqWinTunTestInstall_' + [guid]::NewGuid().ToString('N')
    $configMutexName = 'Global\XqWinTunTestConfig_' + [guid]::NewGuid().ToString('N')
    $updateMutexName = 'Local\XqWinTunTestUpdate_' + [guid]::NewGuid().ToString('N')
    $updateArgs = @{ InstallMutexName=$installMutexName; ConfigMutexName=$configMutexName; UpdateMutexName=$updateMutexName }
    New-Item -ItemType Directory -Force -Path $deploy | Out-Null
    . (Join-Path $scripts 'xq_wintun.ps1')

    # 使用真实的 routes.json / Mihomo 响应形状，避免测试掩盖生产接口边界。
    [IO.File]::WriteAllText($env:XQ_WINTUN_ROUTES_FILE, (@{
        routes = @(
            @{ name = 'us'; port = 17001; mode = 'proxy'; group = '美国出口'; region = 'US' }
            @{ name = 'built-in'; port = 17002; mode = 'proxy'; group = 'default'; region = '' }
        )
        defaultRoute = 'us'
        mihomo = @{ controller = 'http://127.0.0.1:9090'; secret = 'ControllerSecret' }
    } | ConvertTo-Json -Depth 8))

    $verificationCalls = 0
    function Get-XqRouteVerification {
        $script:verificationCalls++
        [pscustomobject]@{
            version = 2
            service = 'PASS'
            inSession = $false
            targets = @(
                [pscustomobject]@{ name='us'; host='127.0.0.1'; port=17001; region='US'; expectedCountry='US'; upstream='PASS'; upstreamIp='203.0.113.9'; country='US'; tunIp='198.51.100.7'; endToEnd='PASS'; countryCheck='PASS'; result='PASS'; note='ok' }
                [pscustomobject]@{ name='v6'; host='127.0.0.1'; port=17002; region='SG'; expectedCountry='SG'; upstream='PASS'; upstreamIp='2001:db8::1'; country='SG'; tunIp='2001:db8:1::2'; endToEnd='FAIL'; countryCheck='PASS'; result='FAIL'; note='timeout' }
            )
        }
    }
    $sessionFakeEnabled = $true
    function Get-XqSessionProcess {
        param([string]$Name)
        if (-not $script:sessionFakeEnabled -or $Name -notlike 'xq-tun-run*') { return @() }
        @(
            [pscustomobject]@{ Id=41001; ProcessName='xq-tun-run'; StartTime=(Get-Date).AddMinutes(-2); SessionId=0; Path='C:\fake\xq-tun-run.exe' }
            [pscustomobject]@{ Id=41002; ProcessName='xq-tun-run-17001'; StartTime=(Get-Date).AddMinutes(-1); SessionId=0; Path='C:\fake\xq-tun-run-17001.exe' }
        )
    }
    $desktopStarts = 0
    function Start-XqDesktopProcess { param([string]$FilePath,[string]$Arguments,[int]$TimeoutMs) $script:desktopStarts++; $true }
    function Test-XqSocks5Upstream {
        param([string]$ProxyHost,[int]$ProxyPort,[int]$TimeoutMs)
        [pscustomobject]@{ Reachable=$true; Socks5Tcp=$true; UdpAssociate=$true; RelayEndpoint='127.0.0.1:1'; Error='' }
    }
    function Get-CimInstance {
        param([string]$ClassName,[string]$Filter)
        if ($ClassName -eq 'Win32_OperatingSystem') { return [pscustomobject]@{ Caption='Windows Test'; BuildNumber='99999' } }
        @()
    }
    function Get-Service { param([string]$Name,[string]$ErrorAction) $null }
    function Get-NetTCPConnection { @() }
    # 先用真实配置验证主启动壳与槽位启动壳都被识别，再替换为抛错替身覆盖 section 隔离。
    $diagLauncher = Join-Path $deploy 'xq-tun-run.exe'
    $diagSlot = Join-Path $deploy 'routes\xq-tun-run-17001.exe'
    New-Item -ItemType Directory -Force -Path (Split-Path $diagSlot) | Out-Null
    [IO.File]::WriteAllText($diagLauncher, 'main')
    [IO.File]::WriteAllText($diagSlot, 'slot')
    $diagConfigPath = Join-Path $env:ProgramFiles 'ProxiFyre\app-config.json'
    New-Item -ItemType Directory -Force -Path (Split-Path $diagConfigPath) | Out-Null
    $diagConfig = [ordered]@{ bypassLan=$true; proxies=@(
        [ordered]@{ includeChildren=$true; appNames=@($diagLauncher); socks5ProxyEndpoint='127.0.0.1:3066'; supportedProtocols=@('TCP','UDP'); supportedAddressFamilies=@('IPv4') }
        [ordered]@{ includeChildren=$true; appNames=@($diagSlot); socks5ProxyEndpoint='127.0.0.1:17001'; supportedProtocols=@('TCP','UDP'); supportedAddressFamilies=@('IPv4') }
    ) }
    [IO.File]::WriteAllText($diagConfigPath,($diagConfig|ConvertTo-Json -Depth 6))
    $diagConfigResult = Test-XqProxiFyreConfig -ConfigPath $diagConfigPath -LauncherPath $diagLauncher
    if (-not $diagConfigResult.Valid -or @($diagConfigResult.Rules | Where-Object { -not $_.HasLauncher }).Count -ne 0) { throw '诊断配置未识别主启动壳和槽位启动壳' }
    $throwDiagConfig = $false
    $realDiagConfig = ${function:Test-XqProxiFyreConfig}
    function Test-XqProxiFyreConfig { param([string]$ConfigPath,[string]$LauncherPath,[switch]$BeforeInstall) if ($script:throwDiagConfig) { throw '诊断测试故障' }; & $script:realDiagConfig @PSBoundParameters }
    $logDir = Join-Path $env:LOCALAPPDATA 'xq-setup'
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
    [IO.File]::WriteAllText((Join-Path $logDir 'setup-20260101-000000-000.log'), @'
token=测试令牌 203.0.113.9 192.168.1.44 8.8.8.8 2001:db8::1 ::1 127.0.0.1 Node Secret Name
https://private.example/a?token=秘密 socks5://user:pass@private.example/x vless://user:pass@private.example/x ss://secret@private.example/x pipe://private-pipe-name \\.\pipe\json-pipe \\\\.\\pipe\\escaped-pipe
Authorization: Bearer BearerSecret Authorization: Basic BasicSecret {"secret": "JsonSecret with space", "token":"JsonToken"} SeedUser seeduser SEEDUSER SeedComputer seedcomputer SEEDCOMPUTER
版本=2.1.3.0 FileVersion: 3.4.8.1 WinpkFilter 5.6.7.8 installed, LAN 192.168.1.44
version word nearby, LAN 198.51.100.7
ProxiFyre版本=2.1.3.0 conversion 10.0.0.1
'@)
    function Resolve-XqMihomoController { [pscustomobject]@{ Transport='Pipe'; Secret='ControllerSecret'; PipeName='private-pipe-name' } }
    function Invoke-XqMihomoApi {
        param($Method,$Path,$Controller,$TimeoutMs)
        if ($Path -eq '/version') { return [pscustomobject]@{ version='MihomoVersion-unique-7f31' } }
        if ($Path -eq '/proxies') {
            return [pscustomobject]@{ proxies = [pscustomobject]@{
                '美国出口' = [pscustomobject]@{ type='Selector'; now='Node Secret Name'; history=@([pscustomobject]@{delay=42}) }
                'Node Secret Name' = [pscustomobject]@{ type='Socks5'; name='Node Secret Name'; history=@([pscustomobject]@{delay=41}) }
                'default' = [pscustomobject]@{ type='Selector'; now='GLOBAL'; history=@([pscustomobject]@{delay=99}) }
                'GLOBAL' = [pscustomobject]@{ type='Direct'; name='GLOBAL'; history=@() }
            } }
        }
        if ($Path -eq '/providers/proxies') { return [pscustomobject]@{ providers = [pscustomobject]@{} } }
        return [pscustomobject]@{}
    }
    $goodReport = Invoke-XqDiag -NoNetwork
    $goodText = Get-Content -LiteralPath $goodReport -Raw
    if ($goodText -notmatch '端口=3066,.*包含启动壳=True' -or $goodText -notmatch '端口=17001,.*包含启动壳=True') { throw 'ProxiFyre section 未显示两条启动壳规则' }
    if ($goodText -notmatch 'MihomoVersion-unique-7f31') { throw 'Mihomo /version 结果未写入报告' }
    $throwDiagConfig = $true
    $report = Invoke-XqDiag -NoNetwork
    if (-not (Test-Path -LiteralPath $report)) { throw '诊断报告未生成' }
    $text = Get-Content -LiteralPath $report -Raw
    foreach ($section in '概览','服务','ProxiFyre 配置','routes.json','监听','握手','Mihomo','端到端','活动会话','托盘','最新安装日志') {
        if ($text -notmatch [regex]::Escape("[$section]")) { throw "缺少诊断 section: $section" }
    }
    if ($text -notmatch '错误: 诊断测试故障') { throw '诊断 section 出错后未保留错误信息' }
    if ($text -notmatch 'slot=.*main' -or $text -notmatch 'slot=.*17001') { throw '活动会话未从启动壳名称识别槽位' }
    if ($text -match '测试令牌|秘密|203\.0\.113\.9|192\.168\.1\.44|8\.8\.8\.8|2001:db8::1|private\.example|SeedUser|seeduser|SEEDUSER|SeedComputer|seedcomputer|SEEDCOMPUTER|ControllerSecret|private-pipe-name|Node Secret Name|BearerSecret|BasicSecret|JsonSecret|JsonToken|with space|json-pipe|escaped-pipe') {
        $leaks = @(($text -split "`r?`n") | Where-Object { $_ -match '测试令牌|秘密|203\.0\.113\.9|192\.168\.1\.44|8\.8\.8\.8|2001:db8::1|private\.example|SeedUser|seeduser|SEEDUSER|SeedComputer|seedcomputer|SEEDCOMPUTER|ControllerSecret|private-pipe-name|Node Secret Name|BearerSecret|BasicSecret|JsonSecret|JsonToken|with space|json-pipe|escaped-pipe' } | Select-Object -First 3)
        throw ('诊断报告未脱敏: ' + ($leaks -join ' || '))
    }
    foreach ($kept in '127.0.0.1','::1','美国出口','2.1.3.0','节点#') {
        if ($text -notmatch [regex]::Escape($kept)) { throw "诊断报告应保留 $kept" }
    }
    if ($text -match 'conversion 10\.0\.0\.1') { throw 'conversion 前缀旁的真实地址被误当版本号保留' }
    if ($text -notmatch 'delay=41') { throw 'Mihomo 未使用选中节点自身的延迟' }
    if ($text -match 'Node Secret Name') { throw '安装日志中的节点名未哈希' }
    if ($text -notmatch 'default: 节点=GLOBAL') { throw 'Mihomo 组名或内置节点不应哈希' }
    if ($text -notmatch 'secret=<已隐藏>' -or $text -notmatch 'secretState=已设置') { throw '控制器 secret 状态未按脱敏规则输出' }
    if ($text -notmatch '跳过: -NoNetwork') { throw 'NoNetwork 未记录' }
    if ($verificationCalls -ne 0) { throw '-NoNetwork 意外执行了端到端验证' }
    $networkReport = Invoke-XqDiag
    if ($verificationCalls -ne 1) { throw '端到端验证调用次数错误' }
    $networkText = Get-Content -LiteralPath $networkReport -Raw
    if ($networkText -match '203\.0\.113\.9|2001:db8::1|2001:db8:1::2') { throw '端到端报告暴露了完整地址' }
    if ($networkText -notmatch '目标=us.*203\.0\.\*\.\*.*US.*PASS' -or $networkText -notmatch '目标=v6.*2001:db8:\*.*SG.*FAIL') { throw '端到端报告未按目标输出掩码、国家和结果' }
    if ($networkText -notmatch '2\.1\.3\.0|3\.4\.8\.1|5\.6\.7\.8') { throw '版本号可读性断言失败' }
    $sessionFakeEnabled = $false
    1..11 | ForEach-Object { $f = Join-Path (Join-Path $deploy 'diag') ("xq-diag-20260101-{0:D2}.txt" -f $_); [IO.File]::WriteAllText($f, 'old') }
    Invoke-XqDiag -NoNetwork | Out-Null
    if (@(Get-ChildItem -LiteralPath (Join-Path $deploy 'diag') -Filter 'xq-diag-*.txt').Count -gt 10) { throw '诊断报告未限制为最近十份' }
    $source = Join-Path $tmp 'source\scripts'
    New-Item -ItemType Directory -Force -Path $source | Out-Null
    Copy-Item -LiteralPath (Join-Path $scripts 'xq_wintun.ps1') -Destination (Join-Path $source 'xq_wintun.ps1')
    Copy-Item -LiteralPath (Join-Path $scripts 'xq-tun-run.cs') -Destination (Join-Path $source 'xq-tun-run.cs')
    Copy-Item -LiteralPath (Join-Path $scripts 'xq-tun-tray.cs') -Destination (Join-Path $source 'xq-tun-tray.cs')
    $launcher = Join-Path $deploy 'xq-tun-run.exe'
    $tray = Join-Path $deploy 'xq-tun-tray.exe'
    $slotDir = Join-Path $deploy 'routes'
    New-Item -ItemType Directory -Force -Path $slotDir | Out-Null
    [IO.File]::WriteAllText($launcher, 'launcher')
    Copy-Item -LiteralPath $launcher -Destination (Join-Path $slotDir 'xq-tun-run-17001.exe')
    [IO.File]::WriteAllText($tray, '# xq_wintun-tray-api: 5', [Text.Encoding]::Unicode)
    $build = [ordered]@{
        version = 1
        source = (Split-Path -Parent $source)
        launcher = [ordered]@{ sourceHash = (Get-XqUpdateHash (Join-Path $source 'xq-tun-run.cs')); exeHash = (Get-XqUpdateHash $launcher) }
        tray = [ordered]@{ sourceHash = (Get-XqUpdateHash (Join-Path $source 'xq-tun-tray.cs')); exeHash = (Get-XqUpdateHash $tray) }
    }
    [IO.File]::WriteAllText((Join-Path $deploy 'build-info.json'), ($build | ConvertTo-Json -Depth 5), [Text.UTF8Encoding]::new($false))
    [IO.File]::WriteAllText((Join-Path $deploy 'xq_wintun.ps1'), "# 旧脚本`r`n# xq_wintun-tray-api: 5`r`n")
    Invoke-XqUpdate -Source (Split-Path -Parent $source) @updateArgs
    if (@(Get-ChildItem -LiteralPath $deploy -Filter 'xq_wintun.ps1.*.bak').Count -ne 1) { throw '脚本更新未创建备份' }
    if ((Get-Content -LiteralPath (Join-Path $deploy 'xq_wintun.ps1') -Raw) -notmatch 'function Invoke-XqDiag') { throw '脚本未部署' }
    1..6 | ForEach-Object {
        Add-Content -LiteralPath (Join-Path $source 'xq_wintun.ps1') -Value ("# 测试备份 $_")
        Invoke-XqUpdate -Source (Split-Path -Parent $source) @updateArgs | Out-Null
    }
    if (@(Get-ChildItem -LiteralPath $deploy -Filter 'xq_wintun.ps1.*.bak' -File).Count -gt 5) { throw '脚本备份超过五份' }
    $infoBeforeCheck = Get-XqUpdateHash (Join-Path $deploy 'build-info.json')
    $checkHashes = @($launcher,$tray,(Join-Path $deploy 'xq_wintun.ps1')) + @(Get-ChildItem -LiteralPath $slotDir -Filter 'xq-tun-run-*.exe' -File | ForEach-Object FullName) | ForEach-Object { Get-XqUpdateHash $_ }
    $checkBaks = @(Get-ChildItem -LiteralPath $deploy -Filter '*.bak' -File -ErrorAction SilentlyContinue | ForEach-Object Name)
    $checkStages = @(Get-ChildItem -LiteralPath $deploy -Filter '.stage-*' -Directory -ErrorAction SilentlyContinue | ForEach-Object Name)
    $desktopStartsBeforeCheck = $desktopStarts
    Invoke-XqUpdate -Check @updateArgs
    $checkAfterHashes = @($launcher,$tray,(Join-Path $deploy 'xq_wintun.ps1')) + @(Get-ChildItem -LiteralPath $slotDir -Filter 'xq-tun-run-*.exe' -File | ForEach-Object FullName) | ForEach-Object { Get-XqUpdateHash $_ }
    $checkAfterBaks = @(Get-ChildItem -LiteralPath $deploy -Filter '*.bak' -File -ErrorAction SilentlyContinue | ForEach-Object Name)
    $checkAfterStages = @(Get-ChildItem -LiteralPath $deploy -Filter '.stage-*' -Directory -ErrorAction SilentlyContinue | ForEach-Object Name)
    if ((Get-XqUpdateHash (Join-Path $deploy 'build-info.json')) -ne $infoBeforeCheck -or (Compare-Object $checkHashes $checkAfterHashes) -or (Compare-Object $checkBaks $checkAfterBaks) -or (Compare-Object $checkStages $checkAfterStages) -or $desktopStarts -ne $desktopStartsBeforeCheck) { throw '-Check 修改了文件、备份、stage 或启动了托盘' }
    Invoke-XqUpdate -Source (Split-Path -Parent $source) -Check @updateArgs
    Remove-Item -LiteralPath (Join-Path $deploy 'build-info.json') -Force
    Remove-Item -LiteralPath $launcher,$tray -Force
    Remove-Item -LiteralPath $slotDir -Recurse -Force
    New-Item -ItemType Directory -Force -Path $slotDir | Out-Null
    [IO.File]::WriteAllText((Join-Path $slotDir 'xq-tun-run-17001.exe'),'stale slot')
    [IO.File]::WriteAllText((Join-Path $slotDir 'xq-tun-run-17002.exe'),'stale slot 2')
    Invoke-XqUpdate -Source (Split-Path -Parent $source) @updateArgs
    if (-not (Test-Path -LiteralPath $launcher) -or -not (Test-Path -LiteralPath $tray) -or (Get-XqUpdateHash $launcher) -ne (Get-XqUpdateHash (Join-Path $slotDir 'xq-tun-run-17001.exe'))) { throw '启动壳或托盘编译部署失败，或槽位副本未刷新' }
    # 记忆的源目录、检查模式、语法错误和备份清理边界。
    $rememberedInfoHash = Get-XqUpdateHash (Join-Path $deploy 'build-info.json')
    $rememberedOutput = Invoke-XqUpdate @updateArgs 6>&1 | Out-String
    if ($global:LASTEXITCODE -ne 0 -or $rememberedOutput -notmatch '已是最新') { throw '没有使用记忆的源目录，或第二次运行未报告最新' }
    if ((Get-XqUpdateHash (Join-Path $deploy 'build-info.json')) -ne $rememberedInfoHash) { throw '最新检查修改了 build-info' }
    # 之后 route sync-pf 新增的槽位副本与主启动壳相同，不算需要更新；内容不同才更新。
    $lateSlot = Join-Path $slotDir 'xq-tun-run-17003.exe'
    Copy-Item -LiteralPath $launcher -Destination $lateSlot
    if ((Invoke-XqUpdate -Check @updateArgs 6>&1 | Out-String) -notmatch '启动壳: 已是最新') { throw '新增的槽位副本被误报为需要更新' }
    [IO.File]::WriteAllText($lateSlot,'stale slot')
    if ((Invoke-XqUpdate -Check @updateArgs 6>&1 | Out-String) -notmatch '启动壳: 将更新') { throw '槽位副本与主启动壳不同时未提示更新' }
    Remove-Item -LiteralPath $lateSlot -Force
    # 源码只有换行不同时不算变化。
    $launcherSource = Join-Path $source 'xq-tun-run.cs'
    $launcherText = [Text.Encoding]::Latin1.GetString([IO.File]::ReadAllBytes($launcherSource)).Replace("`r`n","`n")
    foreach ($eol in "`r`n","`n") {
        [IO.File]::WriteAllBytes($launcherSource,[Text.Encoding]::Latin1.GetBytes($launcherText.Replace("`n",$eol)))
        if ((Invoke-XqUpdate -Check @updateArgs 6>&1 | Out-String) -notmatch '启动壳: 已是最新') { throw '换行不同被误报为需要更新' }
    }
    # 主启动壳和副本一起被换掉时，副本仍与它相同，只能靠记录的 exeHash 发现。
    foreach ($path in @($launcher) + @(Get-ChildItem -LiteralPath $slotDir -Filter 'xq-tun-run-*.exe' -File | ForEach-Object FullName)) { [IO.File]::WriteAllText($path,'replaced') }
    if ((Invoke-XqUpdate -Check @updateArgs 6>&1 | Out-String) -notmatch '启动壳: 将更新') { throw '启动壳被替换后未提示更新' }
    $sourceScriptPath = Join-Path $source 'xq_wintun.ps1'
    $sourceBeforeSyntax = [IO.File]::ReadAllText($sourceScriptPath,[Text.Encoding]::UTF8)
    Add-Content -LiteralPath $sourceScriptPath -Value "`nfunction xq_test_broken {`n"
    $deployedBeforeSyntax = Get-XqUpdateHash (Join-Path $deploy 'xq_wintun.ps1')
    Invoke-XqUpdate -Source (Split-Path -Parent $source) @updateArgs | Out-Null
    if ($global:LASTEXITCODE -ne 1 -or (Get-XqUpdateHash (Join-Path $deploy 'xq_wintun.ps1')) -ne $deployedBeforeSyntax) { throw '语法错误源脚本未被拒绝' }
    [IO.File]::WriteAllText($sourceScriptPath,$sourceBeforeSyntax,[Text.UTF8Encoding]::new($true))
    $unrelatedBak = Join-Path $deploy 'unrelated.bak'
    $invalidTimestampBak = Join-Path $deploy 'xq_wintun.ps1.20261399-999999.bak'
    [IO.File]::WriteAllText($unrelatedBak,'keep'); [IO.File]::WriteAllText($invalidTimestampBak,'keep')
    Add-Content -LiteralPath $sourceScriptPath -Value "`n# 备份裁剪回归"
    Invoke-XqUpdate -Source (Split-Path -Parent $source) @updateArgs | Out-Null
    if (-not (Test-Path -LiteralPath $unrelatedBak) -or -not (Test-Path -LiteralPath $invalidTimestampBak)) { throw '备份清理误删非标准备份名' }
    $oddMarker = Join-Path $tmp 'odd-marker.exe'
    [IO.File]::WriteAllBytes($oddMarker,([byte[]](0x7f) + [Text.Encoding]::Unicode.GetBytes('# xq_wintun-tray-api: 77')))
    if ((Get-XqTrayApiMarker -Path $oddMarker -FromExe) -ne '# xq_wintun-tray-api: 77') { throw '托盘奇数字节对齐标记未找到' }
    $evenMarker = Join-Path $tmp 'even-marker.exe'
    [IO.File]::WriteAllBytes($evenMarker,[Text.Encoding]::Unicode.GetBytes('# xq_wintun-tray-api: 78'))
    if ((Get-XqTrayApiMarker -Path $evenMarker -FromExe) -ne '# xq_wintun-tray-api: 78') { throw '托盘偶数字节对齐标记未找到' }
    $trayBytesBeforeMarkerCase = [IO.File]::ReadAllBytes($tray)
    $buildInfoBeforeMarkerCase = [IO.File]::ReadAllText((Join-Path $deploy 'build-info.json'),[Text.Encoding]::UTF8)
    [IO.File]::WriteAllBytes($tray,[Text.Encoding]::Unicode.GetBytes('# xq_wintun-tray-api: 99'))
    $markerInfo = ConvertFrom-Json $buildInfoBeforeMarkerCase
    $markerInfo.tray.exeHash = Get-XqUpdateHash $tray
    [IO.File]::WriteAllText((Join-Path $deploy 'build-info.json'),($markerInfo|ConvertTo-Json -Depth 6),[Text.UTF8Encoding]::new($false))
    $markerPlan = Invoke-XqUpdate -Source (Split-Path -Parent $source) -Check @updateArgs 6>&1 | Out-String
    if ($markerPlan -notmatch '控制脚本: 将跳过') { throw '旧托盘标记缺失时计划未跳过控制脚本' }
    [IO.File]::WriteAllBytes($tray,$trayBytesBeforeMarkerCase)
    [IO.File]::WriteAllText((Join-Path $deploy 'build-info.json'),$buildInfoBeforeMarkerCase,[Text.UTF8Encoding]::new($false))

    # 更新互斥锁拒绝，使用测试名称，绝不触碰生产互斥锁。
    $mutexHolder = Join-Path $tmp 'hold-mutex.ps1'
    [IO.File]::WriteAllText($mutexHolder, 'param([string]$Name,[string]$Ready,[string]$Release); $m=[Threading.Mutex]::new($true,$Name); [IO.File]::WriteAllText($Ready,"ready"); while(-not (Test-Path -LiteralPath $Release)){Start-Sleep -Milliseconds 20}; $null=$m.ReleaseMutex(); $m.Dispose()', [Text.UTF8Encoding]::new($false))
    foreach ($mutexCase in @(@{Name=$installMutexName; Label='安装'},@{Name=$configMutexName; Label='配置'},@{Name=$updateMutexName; Label='更新'})) {
        $readyPath = Join-Path $tmp ("$($mutexCase.Label)-ready")
        $releasePath = Join-Path $tmp ("$($mutexCase.Label)-release")
        $holder = Start-Process -FilePath 'pwsh' -ArgumentList @('-NoProfile','-File',$mutexHolder,$mutexCase.Name,$readyPath,$releasePath) -WindowStyle Hidden -PassThru
        $clock = [Diagnostics.Stopwatch]::StartNew(); while (-not (Test-Path -LiteralPath $readyPath) -and $clock.ElapsedMilliseconds -lt 5000) { Start-Sleep -Milliseconds 20 }
        if (-not (Test-Path -LiteralPath $readyPath)) { throw "无法取得测试$($mutexCase.Label)锁" }
        try {
            Invoke-XqUpdate -Source (Split-Path -Parent $source) @updateArgs | Out-Null
            if ($global:LASTEXITCODE -ne 1) { throw "持有测试$($mutexCase.Label)锁时更新未拒绝" }
        } finally { [IO.File]::WriteAllText($releasePath,'release'); $null = $holder.WaitForExit(5000); if (-not $holder.HasExited) { $holder.Kill() } }
    }

    # 直接覆盖托盘进程枚举，验证只停止同一路径、可见窗口/不可读路径跳过、启动失败回滚。
    $trayScenario = 'same'; $trayVisible = $false; $trayStarts = 0; $trayStops = 0; $trayTimeout = 0
    $fakeTrayProcess = [pscustomobject]@{ Id=49991; Path=(Join-Path $tmp 'fake-tray.exe'); MainWindowHandle=0 }
    Add-Member -InputObject $fakeTrayProcess -MemberType ScriptMethod -Name WaitForExit -Value { param([int]$Milliseconds); $true } -Force
    function Get-XqSessionProcess {
        param([string]$Name)
        if ($Name -eq 'xq-tun-tray' -and $script:trayScenario -eq 'same') { return @($script:fakeTrayProcess) }
        if ($Name -eq 'xq-tun-tray' -and $script:trayScenario -eq 'other') { return @([pscustomobject]@{ Id=49992; Path=(Join-Path $tmp 'other-tray.exe'); MainWindowHandle=0 }) }
        if ($Name -eq 'xq-tun-tray' -and $script:trayScenario -eq 'unreadable') { return @([pscustomobject]@{ Id=49993 }) }
        return @()
    }
    $realTrayVisibleWindow = ${function:Test-XqTrayProcessVisibleWindow}
    function Test-XqTrayProcessVisibleWindow { param($Process) [bool]$script:trayVisible }
    function Stop-Process { param($InputObject,[int]$Id,[switch]$Force,[string]$ErrorAction); $script:trayStops++ }
    function Start-XqDesktopProcess { param([string]$FilePath,[string]$Arguments,[int]$TimeoutMs); $script:trayTimeout=$TimeoutMs; $script:trayStarts++; if ($script:trayStarts -eq 1 -and $script:trayFailStart) { return $false }; $true }
    $swapOld = Join-Path $tmp 'swap-old.exe'; $swapStage = Join-Path $tmp 'swap-stage.exe'
    [IO.File]::WriteAllText($swapOld,'old'); [IO.File]::WriteAllText($swapStage,'new'); $fakeTrayProcess.Path=$swapOld
    $trayFailStart=$false; $swapResult=Invoke-XqTrayUpdateSwap -TrayPath $swapOld -NewPath $swapStage
    if (-not $swapResult.Success -or (Get-Content $swapOld -Raw) -ne 'new' -or $trayStops -ne 1 -or $trayTimeout -ne 10000 -or (Get-ChildItem $tmp -Filter '*.update.bak' -File).Count -ne 0) { throw '托盘成功替换未按预期停止、启动或清理备份' }
    [IO.File]::WriteAllText($swapOld,'old2'); [IO.File]::WriteAllText($swapStage,'new2'); $trayStarts=0; $trayFailStart=$true
    $swapResult=Invoke-XqTrayUpdateSwap -TrayPath $swapOld -NewPath $swapStage
    if ($swapResult.Success -or (Get-Content $swapOld -Raw) -ne 'old2' -or $trayStarts -lt 2) { throw '托盘启动失败未正确回滚' }
    [IO.File]::WriteAllText($swapStage,'visible'); $trayVisible=$true; $trayFailStart=$false; $stopsBeforeVisible=$trayStops
    $swapResult=Invoke-XqTrayUpdateSwap -TrayPath $swapOld -NewPath $swapStage
    if (-not $swapResult.Skipped -or $trayStops -ne $stopsBeforeVisible) { throw '可见托盘未跳过替换' }
    $trayVisible=$false; $trayScenario='unreadable'; [IO.File]::WriteAllText($swapStage,'unreadable')
    $swapResult=Invoke-XqTrayUpdateSwap -TrayPath $swapOld -NewPath $swapStage
    if (-not $swapResult.Skipped) { throw '不可读路径托盘未跳过替换' }
    $trayScenario='other'; [IO.File]::WriteAllText($swapStage,'other'); $stopsBeforeOther=$trayStops; $swapResult=Invoke-XqTrayUpdateSwap -TrayPath $swapOld -NewPath $swapStage
    if (-not $swapResult.Success -or $trayStops -ne $stopsBeforeOther -or (Get-Content $swapOld -Raw) -ne 'other') { throw '其他路径托盘错误阻塞或被停止' }

    # 用真实的 WinForms 进程验证 EnumWindows 对隐藏窗口和 owned 窗口的判断。
    Set-Item Function:\Test-XqTrayProcessVisibleWindow $realTrayVisibleWindow
    Remove-Item Function:\Stop-Process -ErrorAction SilentlyContinue
    $helperSource = Join-Path $tmp 'window-helper.cs'
    $realTrayPath = Join-Path $tmp 'xq-tun-tray.exe'
    $helperText = @'
using System; using System.Drawing; using System.IO; using System.Windows.Forms;
static class P { [STAThread] static void Main(string[] a) { var owner=new Form {ShowInTaskbar=false,StartPosition=FormStartPosition.Manual,Location=new Point(-32000,-32000),Size=new Size(10,10)}; var h=owner.Handle; if(a[0]=="owned") { var d=new Form {ShowInTaskbar=false,StartPosition=FormStartPosition.Manual,Location=new Point(-32000,-32000),Size=new Size(120,80),FormBorderStyle=FormBorderStyle.FixedToolWindow}; d.Shown+=(s,e)=>File.WriteAllText(a[1],"ready"); d.Show(owner); } else { var t=new Timer {Interval=200}; t.Tick+=(s,e)=>{t.Stop();File.WriteAllText(a[1],"ready");}; t.Start(); } Application.Run(); } }
'@
    [IO.File]::WriteAllText($helperSource,$helperText,[Text.UTF8Encoding]::new($false))
    $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    & $csc /nologo /target:winexe /r:System.Windows.Forms.dll /r:System.Drawing.dll /out:$realTrayPath $helperSource | Out-Null
    if (-not (Test-Path -LiteralPath $realTrayPath)) { throw '真实托盘窗口测试程序编译失败' }
    $compiledTrayBytes = [IO.File]::ReadAllBytes($realTrayPath)
    $realTrayProcess = $null; $realTrayMode = ''
    function Get-XqSessionProcess { param([string]$Name); if ($Name -eq 'xq-tun-tray' -and $script:realTrayProcess -and -not $script:realTrayProcess.HasExited) { return @($script:realTrayProcess) }; return @() }
    function Start-XqDesktopProcess { param([string]$FilePath,[string]$Arguments,[int]$TimeoutMs); $script:trayStarts++; $true }
    $hiddenReady = Join-Path $tmp 'hidden.ready'; $realTrayProcess = Start-Process -FilePath $realTrayPath -ArgumentList @('hidden',$hiddenReady) -PassThru
    $clock=[Diagnostics.Stopwatch]::StartNew(); while (-not (Test-Path $hiddenReady) -and $clock.ElapsedMilliseconds -lt 5000) { Start-Sleep -Milliseconds 25 }
    if (-not (Test-Path $hiddenReady)) { throw '隐藏窗口托盘未就绪' }
    $realStage = Join-Path $tmp 'real-stage.exe'; [IO.File]::WriteAllText($realStage,'hidden replacement'); $trayStarts=0
    $realSwap = Invoke-XqTrayUpdateSwap -TrayPath $realTrayPath -NewPath $realStage
    if (-not $realSwap.Success -or -not $realTrayProcess.HasExited -or $trayStarts -ne 1 -or (Get-Content $realTrayPath -Raw) -ne 'hidden replacement') { throw '隐藏窗口托盘未按真实窗口路径替换' }
    [IO.File]::WriteAllBytes($realTrayPath,$compiledTrayBytes)
    $ownedReady = Join-Path $tmp 'owned.ready'; $realTrayProcess = Start-Process -FilePath $realTrayPath -ArgumentList @('owned',$ownedReady) -PassThru
    $clock=[Diagnostics.Stopwatch]::StartNew(); while (-not (Test-Path $ownedReady) -and $clock.ElapsedMilliseconds -lt 5000) { Start-Sleep -Milliseconds 25 }
    if (-not (Test-Path $ownedReady)) { throw 'owned 窗口托盘未就绪' }
    $ownedBytes = [IO.File]::ReadAllBytes($realTrayPath); [IO.File]::WriteAllText($realStage,'owned replacement')
    $realSwap = Invoke-XqTrayUpdateSwap -TrayPath $realTrayPath -NewPath $realStage
    if (-not $realSwap.Skipped -or $realTrayProcess.HasExited -or [Convert]::ToBase64String([IO.File]::ReadAllBytes($realTrayPath)) -ne [Convert]::ToBase64String($ownedBytes)) { throw 'owned 窗口托盘未保持运行并跳过替换' }
    try { if ($realTrayProcess -and -not $realTrayProcess.HasExited) { $realTrayProcess.Kill() ; $realTrayProcess.WaitForExit() } } catch {}

    # 启动壳忙、槽位副本复制失败，以及 swap 阶段才跳过时的脚本/记录回滚。
    $launcherSourceText = [IO.File]::ReadAllText((Join-Path $source 'xq-tun-run.cs'),[Text.Encoding]::UTF8)
    $launcherHeld = $false
    $realTestXqLauncherInUse = ${function:Test-XqLauncherInUse}
    function Test-XqLauncherInUse { param([string]$Path) [bool]$script:launcherHeld }
    Add-Content -LiteralPath (Join-Path $source 'xq-tun-run.cs') -Value "`n// held launcher regression"
    $launcherHeld = $true
    $launcherBeforeHeld = Get-XqUpdateHash $launcher
    $heldOutput = Invoke-XqUpdate -Source (Split-Path -Parent $source) @updateArgs 6>&1 | Out-String
    if ($heldOutput -notmatch '跳过启动壳' -or (Get-XqUpdateHash $launcher) -ne $launcherBeforeHeld) { throw '占用启动壳未整体跳过' }
    $launcherHeld = $false
    $copySourceText = [IO.File]::ReadAllText((Join-Path $source 'xq-tun-run.cs'),[Text.Encoding]::UTF8)
    Add-Content -LiteralPath (Join-Path $source 'xq-tun-run.cs') -Value "`n// slot copy failure regression"
    $copyInfoBefore = Get-XqUpdateHash (Join-Path $deploy 'build-info.json')
    $copyFailDestination = Join-Path $slotDir 'xq-tun-run-17002.exe'
    # 需要 param 块：没有 param 块的函数拿不到 $PSBoundParameters，会以无参数调用真实 Copy-Item。
    function Copy-Item {
        [CmdletBinding()]
        param([string[]]$Path,[string[]]$LiteralPath,[string]$Destination,[switch]$Force)
        if ($Destination -eq $script:copyFailDestination) { throw "测试复制失败: $Destination" }
        Microsoft.PowerShell.Management\Copy-Item @PSBoundParameters
    }
    $copyOutput = Invoke-XqUpdate -Source (Split-Path -Parent $source) @updateArgs 6>&1 | Out-String
    if ($global:LASTEXITCODE -ne 1 -or $copyOutput -notmatch '复制启动壳失败' -or (Get-XqUpdateHash (Join-Path $deploy 'build-info.json')) -ne $copyInfoBefore) { throw '槽位复制失败未停止更新或错误写入 build-info' }
    if ((Get-XqUpdateHash (Join-Path $slotDir 'xq-tun-run-17001.exe')) -ne (Get-XqUpdateHash $launcher) -or (Get-XqUpdateHash $copyFailDestination) -eq (Get-XqUpdateHash $launcher)) { throw '槽位复制故障未发生在第二个槽位' }
    Remove-Item Function:\Copy-Item -ErrorAction SilentlyContinue
    [IO.File]::WriteAllText((Join-Path $source 'xq-tun-run.cs'),$copySourceText,[Text.UTF8Encoding]::new($true))
    Invoke-XqUpdate -Source (Split-Path -Parent $source) @updateArgs | Out-Null
    if ($global:LASTEXITCODE -ne 0 -or (Get-XqUpdateHash $launcher) -ne (Get-XqUpdateHash (Join-Path $slotDir 'xq-tun-run-17001.exe')) -or (Get-XqUpdateHash $launcher) -ne (Get-XqUpdateHash $copyFailDestination)) { throw '解除槽位复制故障后未刷新全部副本' }
    [IO.File]::WriteAllText((Join-Path $source 'xq-tun-run.cs'),$launcherSourceText,[Text.UTF8Encoding]::new($true))
    Set-Item Function:\Test-XqLauncherInUse $realTestXqLauncherInUse

    $srcScriptForSkip = [IO.File]::ReadAllText((Join-Path $source 'xq_wintun.ps1'),[Text.Encoding]::UTF8)
    $srcTrayForSkip = [IO.File]::ReadAllText((Join-Path $source 'xq-tun-tray.cs'),[Text.Encoding]::UTF8)
    if ((Get-XqTrayApiMarker -Path $tray -FromExe) -ne '# xq_wintun-tray-api: 5') { throw "部署托盘旧标记读取失败: $(Get-XqTrayApiMarker -Path $tray -FromExe)" }
    $scriptBeforeSkip = Get-XqUpdateHash (Join-Path $deploy 'xq_wintun.ps1')
    $infoBeforeSkip = ConvertFrom-Json ([IO.File]::ReadAllText((Join-Path $deploy 'build-info.json'),[Text.Encoding]::UTF8))
    $trayRecordBeforeSkip = ConvertTo-Json $infoBeforeSkip.tray -Depth 4 -Compress
    $srcScriptWithoutOldMarker = $srcScriptForSkip -replace '(?m)^# xq_wintun-tray-api: 5\r?\n',''
    $srcTrayWithOldCompatibleMarker = $srcTrayForSkip -replace 'xq_wintun-tray-api: 5','xq_wintun-tray-api: 4'
    [IO.File]::WriteAllText((Join-Path $source 'xq_wintun.ps1'),$srcScriptWithoutOldMarker + "`n# swap-time skip regression`n",[Text.UTF8Encoding]::new($true))
    if ((Get-Content -LiteralPath (Join-Path $source 'xq_wintun.ps1') -Encoding UTF8) -contains '# xq_wintun-tray-api: 5') { throw '交换跳过测试没有移除旧托盘标记' }
    [IO.File]::WriteAllText((Join-Path $source 'xq-tun-tray.cs'),$srcTrayWithOldCompatibleMarker,[Text.UTF8Encoding]::new($true))
    $realGetXqTrayApiMarker = ${function:Get-XqTrayApiMarker}
    function Get-XqTrayApiMarker { param([string]$Path,[switch]$FromExe); if ($FromExe -and [IO.Path]::GetFullPath($Path) -eq [IO.Path]::GetFullPath($tray)) { return '# xq_wintun-tray-api: 999' }; & $script:realGetXqTrayApiMarker @PSBoundParameters }
    function Invoke-XqTrayUpdateSwap { param([string]$TrayPath,[string]$NewPath) [pscustomobject]@{ Success=$false; Skipped=$true; Reason='测试在交换时跳过' } }
    $restoreBaksBefore = @(Get-ChildItem -LiteralPath $deploy -Filter 'xq_wintun.ps1.*.bak' -File | Where-Object { (Get-XqUpdateHash $_.FullName) -eq $scriptBeforeSkip }).Count
    $skipOutput = Invoke-XqUpdate -Source (Split-Path -Parent $source) @updateArgs 6>&1 | Out-String
    $infoAfterSkip = ConvertFrom-Json ([IO.File]::ReadAllText((Join-Path $deploy 'build-info.json'),[Text.Encoding]::UTF8))
    if ($global:LASTEXITCODE -ne 0 -or (Get-XqUpdateHash (Join-Path $deploy 'xq_wintun.ps1')) -ne $scriptBeforeSkip -or (ConvertTo-Json $infoAfterSkip.tray -Depth 4 -Compress) -ne $trayRecordBeforeSkip -or $skipOutput -notmatch '控制脚本') { throw ('交换阶段跳过未恢复旧脚本或保持 build-info: ' + $skipOutput) }
    if (@(Get-ChildItem -LiteralPath $deploy -Filter 'xq_wintun.ps1.*.bak' -File | Where-Object { (Get-XqUpdateHash $_.FullName) -eq $scriptBeforeSkip }).Count -ne $restoreBaksBefore + 1) { throw '交换阶段恢复旧脚本后未保留本次备份' }
    Remove-Item Function:\Invoke-XqTrayUpdateSwap -ErrorAction SilentlyContinue
    Set-Item Function:\Get-XqTrayApiMarker $realGetXqTrayApiMarker
    [IO.File]::WriteAllText((Join-Path $source 'xq_wintun.ps1'),$srcScriptForSkip,[Text.UTF8Encoding]::new($true))
    [IO.File]::WriteAllText((Join-Path $source 'xq-tun-tray.cs'),$srcTrayForSkip,[Text.UTF8Encoding]::new($true))
    $compatScriptBefore = Get-XqUpdateHash (Join-Path $deploy 'xq_wintun.ps1')
    [IO.File]::WriteAllText((Join-Path $source 'xq_wintun.ps1'),$srcScriptForSkip + "`n# compatible swap skip`n",[Text.UTF8Encoding]::new($true))
    [IO.File]::WriteAllText((Join-Path $source 'xq-tun-tray.cs'),$srcTrayForSkip + "`n// compatible swap skip`n",[Text.UTF8Encoding]::new($true))
    function Invoke-XqTrayUpdateSwap { param([string]$TrayPath,[string]$NewPath) [pscustomobject]@{ Success=$false; Skipped=$true; Reason='测试兼容标记交换时跳过' } }
    $compatOutput = Invoke-XqUpdate -Source (Split-Path -Parent $source) @updateArgs 6>&1 | Out-String
    if ($global:LASTEXITCODE -ne 0 -or (Get-XqUpdateHash (Join-Path $deploy 'xq_wintun.ps1')) -eq $compatScriptBefore -or $compatOutput -notmatch '托盘: 已跳过') { throw '旧托盘标记兼容时交换跳过错误恢复了新脚本' }
    Remove-Item Function:\Invoke-XqTrayUpdateSwap -ErrorAction SilentlyContinue
    [IO.File]::WriteAllText((Join-Path $source 'xq_wintun.ps1'),$srcScriptForSkip,[Text.UTF8Encoding]::new($true))
    [IO.File]::WriteAllText((Join-Path $source 'xq-tun-tray.cs'),$srcTrayForSkip,[Text.UTF8Encoding]::new($true))
    $launcherHashBeforeCompileError = Get-XqUpdateHash $launcher
    Add-Content -LiteralPath (Join-Path $source 'xq-tun-run.cs') -Value "`npublic class BrokenSource {"
    Invoke-XqUpdate -Source (Split-Path -Parent $source) @updateArgs | Out-Null
    if ($global:LASTEXITCODE -ne 1 -or (Get-XqUpdateHash $launcher) -ne $launcherHashBeforeCompileError) { throw '编译错误未停止更新或替换启动壳' }
    [IO.File]::WriteAllText((Join-Path $source 'xq-tun-run.cs'),$launcherSourceText,[Text.UTF8Encoding]::new($true))
    Write-Output 'PASS diag/update offline smoke tests'
} finally {
    try { if ($realTrayProcess -and -not $realTrayProcess.HasExited) { $realTrayProcess.Kill(); $realTrayProcess.WaitForExit() } } catch {}
    foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, ($saved[$name] ?? [NullString]::Value)) }
    Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
