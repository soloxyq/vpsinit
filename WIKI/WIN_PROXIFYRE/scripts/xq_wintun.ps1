#requires -Version 7.3
# xq_wintun-tray-api: 4
# xq_wintun-tray-api: 5
# 保留第 4 版供旧托盘确认 shell 地区参数与 -Route，第 5 版新增 route verify -Json。
# ProxiFyre 单终端进程树透明代理与多路路由控制函数 (Windows 11 原生，PowerShell 7.3+)
# 用法:
#   xq_wintun on                                             # 开启后台 ProxiFyreService 与右下角托盘 (不自动进入子会话)
#   xq_wintun off                                            # 停止后台 ProxiFyreService (不自动退出当前窗口)
#   xq_wintun status [-Verify]                               # 免提权查看状态（加 -Verify 比对当前会话新子进程或新启动壳与上游的出口）
#   xq_wintun ui                                             # 打开右下角托盘配置界面 (代理出口 + 多路路由 + 热重载)
#   xq_wintun route [list|nodes|set|ping|verify|alias|default|refresh|sync-pf] # 管理多端口可调路由 (Named Pipe / Clash API 免 UAC 热切换)
#   xq_wintun route verify [<别名|端口|main> ...] [-Json]      # 比对各出口的透明代理路径与上游，并校验国家
#   xq_wintun shell [-Route <name>|-Port <port>] [-US|-SG|-JP|-HK|-DE|-UK|-KR|-NoRegion] [-NoEnv]
#   xq_wintun run   [-Route <name>|-Port <port>] [-NoEnv] <cmd> [args...]
#   xq_wintun start [-Route <name>|-Port <port>] [-NoEnv] <exe> [args...]

function Format-XqWin32Arg {
    param([AllowEmptyString()][string]$Arg)
    if ($null -eq $Arg -or $Arg.Length -eq 0) { return '""' }
    if ($Arg -notmatch '[\s"]') { return $Arg }
    $sb = [System.Text.StringBuilder]::new()
    [void]$sb.Append('"')
    $i = 0
    while ($true) {
        $bs = 0
        while ($i -lt $Arg.Length -and $Arg[$i] -eq '\') { $i++; $bs++ }
        if ($i -eq $Arg.Length) {
            [void]$sb.Append('\', $bs * 2)
            break
        }
        if ($Arg[$i] -eq '"') {
            [void]$sb.Append('\', $bs * 2 + 1)
            [void]$sb.Append('"')
        } else {
            [void]$sb.Append('\', $bs)
            [void]$sb.Append($Arg[$i])
        }
        $i++
    }
    [void]$sb.Append('"')
    return $sb.ToString()
}

function Test-XqSocks5Upstream {
    param(
        [string]$ProxyHost = "127.0.0.1",
        [int]$ProxyPort = 3066,
        [int]$TimeoutMs = 2000
    )
    Set-StrictMode -Off
    $result = [ordered]@{
        Reachable     = $false
        Socks5Tcp     = $false
        UdpAssociate  = $false
        RelayEndpoint = $null
        Error         = $null
    }
    # TCP 可分段返回。连接、认证和 UDP ASSOCIATE 共用一次握手的超时预算。
    function Get-XqRemainingMs {
        $remaining = $TimeoutMs - $clock.ElapsedMilliseconds
        if ($remaining -le 0) { throw "SOCKS5 handshake timeout ($($TimeoutMs)ms)" }
        return [int]$remaining
    }
    function Read-XqSocksBytes([int]$Length) {
        $buffer = [byte[]]::new($Length)
        $offset = 0
        while ($offset -lt $Length) {
            $stream.ReadTimeout = Get-XqRemainingMs
            $read = $stream.Read($buffer, $offset, $Length - $offset)
            if ($read -eq 0) { throw "Truncated SOCKS5 reply" }
            $offset += $read
        }
        return ,$buffer
    }

    $client = [System.Net.Sockets.TcpClient]::new()
    $clock = [Diagnostics.Stopwatch]::StartNew()
    try {
        if (-not $client.ConnectAsync($ProxyHost, $ProxyPort).Wait((Get-XqRemainingMs))) {
            $result.Error = "TCP connect timeout (${TimeoutMs}ms)"
            return [pscustomobject]$result
        }
        $result.Reachable = $true
        $stream = $client.GetStream()
        # 1. SOCKS5 greeting (no-auth: 0x05 0x01 0x00)
        $greet = [byte[]](0x05, 0x01, 0x00)
        $stream.WriteTimeout = Get-XqRemainingMs
        $stream.Write($greet, 0, $greet.Length)
        $resp = Read-XqSocksBytes 2
        if ($resp[0] -ne 5 -or $resp[1] -ne 0) { throw "SOCKS5 auth handshake rejected" }
        $result.Socks5Tcp = $true

        # 2. SOCKS5 UDP ASSOCIATE (0x05 0x03 0x00 0x01 0.0.0.0:0)
        $udpReq = [byte[]](0x05, 0x03, 0x00, 0x01, 0, 0, 0, 0, 0, 0)
        $stream.WriteTimeout = Get-XqRemainingMs
        $stream.Write($udpReq, 0, $udpReq.Length)
        $header = Read-XqSocksBytes 4
        if ($header[0] -ne 5 -or $header[1] -ne 0 -or $header[2] -ne 0) {
            throw "UDP ASSOCIATE unsupported or rejected"
        }
        $relay = switch ($header[3]) {
            1 { [Net.IPAddress]::new((Read-XqSocksBytes 4)).ToString() }
            4 { '[{0}]' -f [Net.IPAddress]::new((Read-XqSocksBytes 16)) }
            3 {
                $length = (Read-XqSocksBytes 1)[0]
                if (-not $length) { throw "Empty SOCKS5 relay domain" }
                [Text.Encoding]::ASCII.GetString((Read-XqSocksBytes $length))
            }
            default { throw "Invalid SOCKS5 reply address type" }
        }
        $port = Read-XqSocksBytes 2
        $result.RelayEndpoint = '{0}:{1}' -f $relay, (([int]$port[0] -shl 8) -bor $port[1])
        $result.UdpAssociate = $true
    } catch {
        $result.Error = $_.Exception.GetBaseException().Message
    } finally {
        $client.Dispose()
    }
    return [pscustomobject]$result
}

function Test-XqProxiFyreConfig {
    param(
        [string]$ConfigPath = (Join-Path $env:ProgramFiles "ProxiFyre\app-config.json"),
        [string]$LauncherPath = (Join-Path $env:LOCALAPPDATA "xq-wintun\xq-tun-run.exe"),
        [switch]$BeforeInstall
    )
    Set-StrictMode -Off
    if (-not (Test-Path -LiteralPath $ConfigPath)) {
        return [pscustomobject]@{ Valid = $false; Reason = "配置文件不存在: $ConfigPath" }
    }
    # 卸载可保留配置。重装预检仍核对规则中的目标路径，启动壳稍后才会编译。
    if (-not $BeforeInstall -and -not (Test-Path -LiteralPath $LauncherPath -PathType Leaf)) {
        return [pscustomobject]@{ Valid = $false; Reason = "启动壳不存在: $LauncherPath" }
    }
    try {
        $rawJson = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8
        if ([string]::IsNullOrWhiteSpace($rawJson)) {
            return [pscustomobject]@{ Valid = $false; Reason = "配置内容不能为空" }
        }
        # PS 7 默认会把只有一个元素的顶层数组展开成对象。
        $cfg = ConvertFrom-Json -InputObject $rawJson -NoEnumerate -ErrorAction Stop
    } catch {
        return [pscustomobject]@{ Valid = $false; Reason = "JSON 解析失败: $($_.Exception.Message)" }
    }
    if ($null -eq $cfg -or $cfg -is [array] -or $cfg -isnot [pscustomobject]) {
        return [pscustomobject]@{ Valid = $false; Reason = "顶层 JSON 必须为对象" }
    }
    if (-not $cfg.PSObject.Properties['bypassLan'] -or $cfg.PSObject.Properties['bypassLan'].Name -cne 'bypassLan' -or ($cfg.bypassLan -isnot [bool]) -or (-not $cfg.bypassLan)) {
        return [pscustomobject]@{ Valid = $false; Reason = "bypassLan 必须为布尔值 true" }
    }
    if (-not $cfg.PSObject.Properties['proxies'] -or $cfg.PSObject.Properties['proxies'].Name -cne 'proxies' -or ($cfg.proxies -isnot [System.Array]) -or ($cfg.proxies.Count -lt 1)) {
        $cnt = if ($cfg.PSObject.Properties['proxies'] -and $cfg.proxies -is [System.Array]) { $cfg.proxies.Count } else { 0 }
        return [pscustomobject]@{ Valid = $false; Reason = "proxies 必须为至少包含 1 条规则的非空数组 (当前: $cnt)" }
    }
    $excludes = $cfg.PSObject.Properties['excludes']
    if ($excludes) {
        if ($excludes.Name -cne 'excludes' -or $excludes.Value -isnot [System.Array]) {
            return [pscustomobject]@{ Valid = $false; Reason = "excludes 必须使用小写字段名，值为字符串数组" }
        }
        foreach ($entry in $excludes.Value) {
            if ($entry -isnot [string] -or [string]::IsNullOrWhiteSpace($entry)) {
                return [pscustomobject]@{ Valid = $false; Reason = "excludes 包含非字符串或空白项" }
            }
        }
    }

    $seenAcrossRules = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    $parsedRules = [System.Collections.Generic.List[object]]::new()
    for ($rIdx = 0; $rIdx -lt $cfg.proxies.Count; $rIdx++) {
        $rule = $cfg.proxies[$rIdx]
        $prefix = if ($rIdx -eq 0) { "" } else { "proxies[$rIdx]: " }
        if ($null -eq $rule -or $rule -isnot [pscustomobject]) {
            return [pscustomobject]@{ Valid = $false; Reason = "proxies[$rIdx] 不是有效的规则对象" }
        }
        # PowerShell 的属性查找忽略大小写，必须核对 JSON 中实际使用的字段名。
        foreach ($name in 'id', 'enabled', 'includeChildren', 'socks5ProxyEndpoint', 'appNames', 'supportedProtocols', 'supportedAddressFamilies') {
            $property = $rule.PSObject.Properties[$name]
            if ($property -and $property.Name -cne $name) {
                return [pscustomobject]@{ Valid = $false; Reason = "${prefix}字段名大小写不正确，应为 $name" }
            }
        }
        if ($rule.PSObject.Properties['enabled'] -and $null -ne $rule.enabled) {
            if (($rule.enabled -isnot [bool]) -or (-not $rule.enabled)) {
                return [pscustomobject]@{ Valid = $false; Reason = "${prefix}enabled 必须缺省、为 null 或布尔值 true" }
            }
        }
        if (-not $rule.PSObject.Properties['includeChildren'] -or ($rule.includeChildren -isnot [bool]) -or (-not $rule.includeChildren)) {
            return [pscustomobject]@{ Valid = $false; Reason = "${prefix}includeChildren 必须为布尔值 true" }
        }
        if (-not $rule.PSObject.Properties['socks5ProxyEndpoint'] -or ($rule.socks5ProxyEndpoint -isnot [string])) {
            return [pscustomobject]@{ Valid = $false; Reason = "${prefix}socks5ProxyEndpoint 必须为字符串" }
        }
        $epMatch = [regex]::Match($rule.socks5ProxyEndpoint, '\A([^:\s]+):([0-9]+)\z')
        $epPort = 0
        if (-not $epMatch.Success -or -not [int]::TryParse($epMatch.Groups[2].Value, [ref]$epPort) -or $epPort -lt 1 -or $epPort -gt 65535) {
            return [pscustomobject]@{ Valid = $false; Reason = "${prefix}socks5ProxyEndpoint 格式无效: $($rule.socks5ProxyEndpoint)" }
        }
        $epHost = $epMatch.Groups[1].Value
        $hostType = [Uri]::CheckHostName($epHost)
        $validHost = if ($epHost -match '\A[0-9.]+\z') {
            $hostType -eq [UriHostNameType]::IPv4 -and $epHost.Split('.').Length -eq 4
        } else {
            $hostType -eq [UriHostNameType]::Dns
        }
        if (-not $validHost) {
            return [pscustomobject]@{ Valid = $false; Reason = "${prefix}代理地址必须为有效的 IPv4 地址或主机名" }
        }

        if (-not $rule.PSObject.Properties['appNames'] -or ($rule.appNames -isnot [System.Array]) -or ($rule.appNames.Count -eq 0)) {
            return [pscustomobject]@{ Valid = $false; Reason = "${prefix}appNames 必须为非空字符串数组" }
        }
        $hasLauncher = $false
        $ruleUniqueApps = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
        foreach ($item in $rule.appNames) {
            if (($item -isnot [string]) -or [string]::IsNullOrWhiteSpace($item)) {
                return [pscustomobject]@{ Valid = $false; Reason = "${prefix}appNames 包含非字符串或空白项" }
            }
            if ($rIdx -eq 0 -and [string]::Equals($item, $LauncherPath, [System.StringComparison]::OrdinalIgnoreCase)) {
                $hasLauncher = $true
            }
            if ($seenAcrossRules.Contains($item)) {
                return [pscustomobject]@{ Valid = $false; Reason = "${prefix}appNames 中的 '$item' 与其他代理规则冲突" }
            }
            [void]$ruleUniqueApps.Add($item)
        }
        foreach ($uApp in $ruleUniqueApps) { [void]$seenAcrossRules.Add($uApp) }
        if ($rIdx -eq 0 -and -not $hasLauncher) {
            return [pscustomobject]@{ Valid = $false; Reason = "appNames 中必须包含启动壳 $LauncherPath" }
        }

        if ($rule.PSObject.Properties['supportedProtocols']) {
            if ($rule.supportedProtocols -isnot [System.Array]) {
                return [pscustomobject]@{ Valid = $false; Reason = "${prefix}supportedProtocols 必须为字符串数组" }
            }
            $hasTcp = $false; $hasUdp = $false
            foreach ($pv in $rule.supportedProtocols) {
                if ($pv -isnot [string]) {
                    return [pscustomobject]@{ Valid = $false; Reason = "${prefix}supportedProtocols 包含非字符串元素" }
                }
                if ([string]::Equals($pv, "TCP", [System.StringComparison]::OrdinalIgnoreCase)) { $hasTcp = $true }
                if ([string]::Equals($pv, "UDP", [System.StringComparison]::OrdinalIgnoreCase)) { $hasUdp = $true }
            }
            if (-not ($hasTcp -and $hasUdp)) {
                return [pscustomobject]@{ Valid = $false; Reason = "${prefix}supportedProtocols 必须同时包含 TCP 与 UDP" }
            }
        }

        if (-not $rule.PSObject.Properties['supportedAddressFamilies'] -or ($rule.supportedAddressFamilies -isnot [System.Array]) -or ($rule.supportedAddressFamilies.Count -ne 1) -or ($rule.supportedAddressFamilies[0] -isnot [string]) -or (-not [string]::Equals($rule.supportedAddressFamilies[0], "IPv4", [System.StringComparison]::OrdinalIgnoreCase))) {
            return [pscustomobject]@{ Valid = $false; Reason = "${prefix}supportedAddressFamilies 必须固定为 [""IPv4""] 以防 IPv6 泄漏" }
        }

        $ruleId = if ($rule.PSObject.Properties['id'] -and $rule.id -is [string]) { $rule.id } else { "rule-$rIdx" }
        $parsedRules.Add([pscustomobject]@{
            Index           = $rIdx
            Id              = $ruleId
            Host            = $epHost
            Port            = $epPort
            Endpoint        = "${epHost}:${epPort}"
            AppNames        = @($rule.appNames)
            AddressFamilies = ($rule.supportedAddressFamilies -join ",")
        })
    }

    $primary = $parsedRules[0]
    $writeUtc = try {
        if ([System.IO.File]::Exists($ConfigPath)) { [System.IO.File]::GetLastWriteTimeUtc($ConfigPath) } else { $null }
    } catch { $null }

    return [pscustomobject]@{
        Valid           = $true
        Reason          = "OK"
        Host            = $primary.Host
        Port            = $primary.Port
        Endpoint        = $primary.Endpoint
        AddressFamilies = $primary.AddressFamilies
        DnsMode         = $(if ($cfg.PSObject.Properties['dns'] -and $cfg.dns -and $cfg.dns.PSObject.Properties['mode'] -and $cfg.dns.mode) { $cfg.dns.mode } else { "Direct" })
        AppCount        = $primary.AppNames.Count
        RuleCount       = $parsedRules.Count
        Rules           = @($parsedRules)
        ConfigWriteUtc  = $writeUtc
    }
}

# ProxiFyre.exe 运行在 Session 0 (LocalSystem)，普通用户调 OpenProcess/Process.StartTime 会被拒绝；
# 经 CIM 查询 Win32_Service.ProcessId 与 Win32_Process.CreationDate 可免提权读取服务启动时刻。
function Get-XqServiceStartUtc {
    param([string]$ServiceName = "ProxiFyreService")
    Set-StrictMode -Off
    try {
        $escaped = $ServiceName.Replace('\', '\\').Replace("'", "\'")
        $svcInfo = Get-CimInstance -ClassName Win32_Service -Filter "Name='$escaped'" -ErrorAction Stop
        if (-not $svcInfo -or $svcInfo.ProcessId -le 0) { return $null }
        $procInfo = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId=$([uint32]$svcInfo.ProcessId)" -ErrorAction Stop
        if (-not $procInfo -or $null -eq $procInfo.CreationDate) { return $null }
        return ([datetime]$procInfo.CreationDate).ToUniversalTime()
    } catch {
        return $null
    }
}

function Test-XqConfigStale {
    param($ConfigWriteUtc, $ServiceStartUtc)
    if ($null -eq $ConfigWriteUtc -or $null -eq $ServiceStartUtc) { return $false }
    return ([datetime]$ConfigWriteUtc -gt ([datetime]$ServiceStartUtc).AddMilliseconds(500))
}

# 只有前台终端能把切到前台的权限交给其他进程；ASFW_ANY 在用户下一次输入后失效。
function Grant-XqForegroundRights {
    try {
        if (-not ("XqWinTun.NativeMethods" -as [type])) {
            Add-Type -Namespace XqWinTun -Name NativeMethods -MemberDefinition '[DllImport("user32.dll")] public static extern bool AllowSetForegroundWindow(int processId);'
        }
        [void][XqWinTun.NativeMethods]::AllowSetForegroundWindow(-1)
    } catch { }
}

# 托盘的单实例互斥体和唤醒事件都在 Local\ 命名空间，只认当前登录会话里的进程。
function Get-XqSessionProcess {
    param([string]$Name)
    $session = [Diagnostics.Process]::GetCurrentProcess().SessionId
    Get-Process -Name $Name -ErrorAction SilentlyContinue | Where-Object SessionId -eq $session
}

# 由桌面 explorer.exe 创建进程。终端关闭时可能结束自己 Job Object 里的全部进程，
# 在 [TUN] 会话里直接启动还会进入透明代理进程树并继承临时环境变量。
function Start-XqDesktopProcess {
    param([string]$FilePath, [string]$Arguments = "", [int]$TimeoutMs = 3000)
    Set-StrictMode -Off
    # explorer 无法启动文件时会弹窗报错，调用要等弹窗关闭才返回；相对路径它按自己的目录解释。
    # 所以只把确实存在的磁盘文件以完整路径交给它，其他情况都按启动失败处理。
    if (-not $FilePath -or -not (Test-Path -LiteralPath $FilePath -PathType Leaf)) { return $false }
    try { $resolved = Resolve-Path -LiteralPath $FilePath -ErrorAction Stop } catch { return $false }
    if ($resolved.Provider.Name -ne "FileSystem") { return $false }
    $FilePath = $resolved.ProviderPath
    $name = [IO.Path]::GetFileNameWithoutExtension($FilePath)
    $before = @(Get-XqSessionProcess -Name $name | ForEach-Object Id)
    $windows = $desktop = $view = $shell = $null
    try {
        $windows = [Activator]::CreateInstance([Type]::GetTypeFromCLSID([guid]"9BA05972-F6A8-11CF-A442-00A0C90A8F39"))
        $hwnd = 0
        # SWC_DESKTOP = 8，SWFO_NEEDDISPATCH = 1。桌面视图的 Application 对象在 explorer.exe 进程内执行。
        $desktop = $windows.FindWindowSW(0, $null, 8, [ref]$hwnd, 1)
        $view = $desktop.Document
        $shell = $view.Application
        # 不指定目录会沿用 explorer 的 System32；托盘菜单打开的终端也从这个目录启动。
        $shell.ShellExecute($FilePath, $Arguments, $HOME, "open", 1)
    } catch {
        return $false
    } finally {
        # 立即释放 explorer 中的 COM 对象，不等垃圾回收。
        foreach ($com in $shell, $view, $desktop, $windows) {
            if ($null -ne $com) { try { [void][Runtime.InteropServices.Marshal]::ReleaseComObject($com) } catch { } }
        }
    }
    # ShellExecute 不返回结果，看到新进程才算启动成功。
    $deadline = [Environment]::TickCount64 + $TimeoutMs
    do {
        if (Get-XqSessionProcess -Name $name | Where-Object Id -notin $before) { return $true }
        Start-Sleep -Milliseconds 100
    } while ([Environment]::TickCount64 -lt $deadline)
    return $false
}

function Send-XqTrayShowSignal {
    param([int]$TimeoutMs = 3000, [string]$EventName = "Local\XqWinTunTray_ShowEvent_v1")
    # 托盘刚启动时可能还没创建唤醒事件；托盘已退出就不再等。
    $deadline = [Environment]::TickCount64 + $TimeoutMs
    do {
        $showEvent = $null
        try {
            if ([Threading.EventWaitHandle]::TryOpenExisting($EventName, [ref]$showEvent)) {
                Grant-XqForegroundRights
                return $showEvent.Set()
            }
        } catch {
            return $false
        } finally {
            if ($showEvent) { $showEvent.Dispose() }
        }
        if (-not (Get-XqSessionProcess -Name "xq-tun-tray")) { return $false }
        Start-Sleep -Milliseconds 100
    } while ([Environment]::TickCount64 -lt $deadline)
    return $false
}

# xq_wintun off 主动停服前通知托盘，以便托盘区分用户主动关闭与服务意外停止。
function Send-XqTrayStopNotice {
    param([string]$EventName = "Local\XqWinTunTray_StopNotice_v1")
    $stopEvent = $null
    try {
        if ([Threading.EventWaitHandle]::TryOpenExisting($EventName, [ref]$stopEvent)) {
            return $stopEvent.Set()
        }
    } catch {
        return $false
    } finally {
        if ($stopEvent) { $stopEvent.Dispose() }
    }
    return $false
}

# 不带 --open 的托盘只在服务运行或正在启动时留下，否则立即退出。
function Test-XqTrayServiceUp {
    $svc = Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue
    [bool]($svc -and $svc.Status -in "Running", "StartPending")
}

# 已有托盘时，ui 唤醒它的配置窗口，其他命令什么都不做。返回 $true 表示已处理完毕；
# 没有托盘，或托盘在等待唤醒期间退出了，返回 $false。
function Invoke-XqRunningTray {
    param([switch]$OpenWindow)
    if (-not (Get-XqSessionProcess -Name "xq-tun-tray")) { return $false }
    if (-not $OpenWindow -or (Send-XqTrayShowSignal)) { return $true }
    $tray = Get-XqSessionProcess -Name "xq-tun-tray" | Select-Object -First 1
    if (-not $tray) { return $false }
    # 事件建立后托盘界面卡住也照样能触发，走到这里的托盘还没有或已不再有唤醒事件；
    # 以管理员身份运行的托盘建立的事件，普通终端无权打开，也走到这里。
    # 它仍持有单实例互斥体，新启动的副本会立即退出，所以只能提示。
    Write-Host "[!] 未能唤醒托盘 (PID $($tray.Id))：它可能卡在启动或退出阶段，或以管理员身份运行。可双击托盘图标打开，或结束该进程后重试。" -ForegroundColor Yellow
    return $true
}

function Start-XqTrayIfAvailable {
    param([switch]$OpenWindow)
    Set-StrictMode -Off
    $trayExe = Join-Path $env:LOCALAPPDATA "xq-wintun\xq-tun-tray.exe"
    if (-not (Test-Path -LiteralPath $trayExe -PathType Leaf)) { return }
    if ((Invoke-XqRunningTray -OpenWindow:$OpenWindow) -or (-not $OpenWindow -and -not (Test-XqTrayServiceUp))) {
        return
    }

    $arguments = if ($OpenWindow) { "--open" } else { "" }
    if ($OpenWindow) { Grant-XqForegroundRights }
    if (-not (Start-XqDesktopProcess -FilePath $trayExe -Arguments $arguments)) {
        # 另一个命令可能刚好启动了托盘，本次的副本被单实例保护挡下后立即退出，看起来像启动失败；
        # 服务也可能在这期间停止了，不带 --open 的托盘会立即退出。这两种情况都不必再从终端启动。
        if ((Invoke-XqRunningTray -OpenWindow:$OpenWindow) -or (-not $OpenWindow -and -not (Test-XqTrayServiceUp))) {
            return
        }
        # 托盘只是辅助界面，启动失败不应中断 shell、run 和 install.ps1。
        $startArgs = @{ FilePath = $trayExe; WorkingDirectory = $HOME; ErrorAction = "Stop" }
        if ($OpenWindow) {
            $startArgs.ArgumentList = $arguments
            # 距上次授权已过了几秒，期间的键盘或鼠标输入会让它失效。
            Grant-XqForegroundRights
        }
        try {
            Start-Process @startArgs | Out-Null
        } catch {
            Write-Host "[!] 托盘启动失败：$($_.Exception.Message)" -ForegroundColor Yellow
            return
        }
        Write-Host "[!] 未能经桌面 explorer.exe 启动托盘，已改由当前终端启动：关闭此终端可能连带结束托盘；托盘会继承此窗口的环境变量，在 [TUN] 窗口中还会进入透明代理进程树。" -ForegroundColor Yellow
    }
    # 另一个命令同时启动的、不带 --open 的托盘可能先拿到单实例保护，本次的副本随即退出，配置窗口靠这次信号打开；
    # 窗口已经打开时，托盘只会把它切到前台。信号落空且已没有托盘进程，说明刚启动的托盘随即退出了。
    if ($OpenWindow -and -not (Send-XqTrayShowSignal) -and -not (Get-XqSessionProcess -Name "xq-tun-tray")) {
        Write-Host "[!] 托盘启动后随即退出，配置窗口没有打开。可重新执行 xq_wintun ui。" -ForegroundColor Yellow
    }
}

function Escape-XqPsSingleQuoted {
    param([AllowEmptyString()][string]$Value)
    if ($null -eq $Value) { return "" }
    # PowerShell 将 ASCII 单引号和 Unicode 弯单引号 (U+2018-U+201B) 均视作单引号定界符，必须全部双写转义。
    return ($Value -replace "['\u2018\u2019\u201A\u201B]", '$&$&')
}

function Invoke-XqWinTunAdmin {
    param([Parameter(Mandatory)][string]$Command)
    # 两条执行路径只接受最后一个整数返回码。中间输出、空结果或异常不能伪造成功。
    $wrapped = @"
`$ErrorActionPreference = 'Stop'
try {
    `$result = @(& {
$Command
    })
    if (`$result.Count -and `$result[-1] -is [int]) { return `$result[-1] }
} catch { }
return 1
"@
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($isAdmin) {
        return & ([scriptblock]::Create($wrapped))
    }
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes("exit (& {`n$wrapped`n})"))
    $p = Start-Process -FilePath "$PSHOME\pwsh.exe" -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ErrorAction Stop -ArgumentList @(
        "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", $encoded
    )
    return $p.ExitCode
}

function Invoke-XqServiceControl {
    param([ValidateSet("Start", "Stop")][string]$Operation)
    $cmd = if ($Operation -eq "Start") {
        "Start-Service -Name 'ProxiFyreService' -ErrorAction Stop"
    } else {
        # UAC 获批后再通知，避免用户确认期间耗尽托盘的主动停服窗口。
        @"
`$notified = & { ${function:Send-XqTrayStopNotice} }
Stop-Service -Name 'ProxiFyreService' -Force -ErrorAction Stop
if (-not `$notified) { return 2 }
"@
    }
    $code = Invoke-XqWinTunAdmin -Command "$cmd`nreturn 0"
    if ($Operation -eq 'Stop' -and $code -eq 2) {
        # 其他管理员账户可能无权访问当前用户的托盘事件。
        $null = Send-XqTrayStopNotice
    } elseif ($code -ne 0) {
        throw "提权执行 $Operation ProxiFyreService 失败 (exit code $code)"
    }
}

function Format-XqMaskedIp {
    param([string]$Ip)
    if ([string]::IsNullOrWhiteSpace($Ip)) { return "<empty>" }
    $t = $Ip.Trim()
    if ($t -match '^(\d+)\.(\d+)\.\d+\.\d+$') {
        return "$($Matches[1]).$($Matches[2]).*.*"
    }
    if (-not $t.Contains('%')) {
        $parsed = $null
        if ([Net.IPAddress]::TryParse($t, [ref]$parsed) -and $parsed.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetworkV6) {
            $bytes = $parsed.GetAddressBytes()
            $first = ((([int]$bytes[0] -shl 8) -bor [int]$bytes[1])).ToString('x')
            $second = ((([int]$bytes[2] -shl 8) -bor [int]$bytes[3])).ToString('x')
            return "$first`:$second`:* (IPv6)"
        }
    }
    return $t
}

function Extract-XqIpFromProbeOutput {
    param([string]$Raw)
    Set-StrictMode -Off
    if ([string]::IsNullOrWhiteSpace($Raw)) { return $null }
    $t = $Raw.Trim()
    $candidate = $null
    if ($t.StartsWith("{")) {
        try {
            $obj = ConvertFrom-Json -InputObject $t -ErrorAction Stop
            if ($obj -and $obj.PSObject.Properties['ip'] -and $obj.ip -is [string]) {
                $candidate = $obj.ip.Trim()
            }
        } catch { }
    }
    if (-not $candidate) {
        $firstLine = ($t -split "\r?\n" | Select-Object -First 1).Trim()
        $candidate = $firstLine
    }
    if (-not $candidate -or $candidate.Contains('%')) { return $null }
    $parsed = $null
    # 先限制字符和形状，避免 TryParse 接受裸数字、十六进制整数或带 zone id 的地址。
    $isV4 = $candidate -match '\A\d{1,3}(?:\.\d{1,3}){3}\z'
    $isV6 = $candidate -match '\A(?=[0-9A-Fa-f:.]*:[0-9A-Fa-f:.]*\z)[0-9A-Fa-f:.]+\z'
    if (($isV4 -or $isV6) -and [Net.IPAddress]::TryParse($candidate, [ref]$parsed)) {
        if (($isV4 -and $parsed.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork) -or
            ($isV6 -and $parsed.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetworkV6)) {
            return $parsed.ToString()
        }
    }
    return $null
}

function Resolve-XqWinTunApplication {
    param([string]$Name)
    Set-StrictMode -Off
    if ([string]::IsNullOrWhiteSpace($Name)) { throw '程序名不能为空。' }
    $extensions = '.exe', '.com', '.cmd', '.bat'
    $notFound = "找不到可执行程序 '$Name'，请检查 PATH 或指定完整路径。"
    if ($Name -match '[\\/:]') {
        # 按字面量解析。切到 Env: 等位置后仍由文件系统展开 ~，相对路径和无盘符根路径沿用上次文件系统位置。
        $psPath = if ($PWD.Provider.Name -ne 'FileSystem' -and $Name -notmatch ':') { "FileSystem::$Name" } else { $Name }
        $provider = $null
        try {
            $path = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($psPath, [ref]$provider, [ref]$null)
            if ($provider.Name -ne 'FileSystem') { throw $notFound }
            $path = [IO.Path]::GetFullPath($path, $ExecutionContext.SessionState.Path.CurrentFileSystemLocation.ProviderPath)
        } catch { throw $notFound }
        if ([IO.Path]::GetExtension($path) -in $extensions) {
            if ([IO.File]::Exists($path)) { return $path }
        } else {
            foreach ($suffix in $extensions) {
                if ([IO.File]::Exists($path + $suffix)) { return $path + $suffix }
            }
        }
    } else {
        $app = Get-Command -Name ([WildcardPattern]::Escape($Name)) -CommandType Application -All -ErrorAction SilentlyContinue |
            Where-Object { $_.Extension -in $extensions } | Select-Object -First 1
        if ($app) { return $app.Path }
    }
    throw $notFound
}

function Get-XqProbeIp {
    param(
        [Parameter(Mandatory)][string]$CurlPath,
        [string]$ProxyUrl,
        [string]$LauncherPath,
        [int]$TimeoutSec = 6
    )
    # 保留 --noproxy 的空参数，即使调用方启用了 Legacy 参数传递。
    $PSNativeCommandArgumentPassing = 'Standard'
    $program = $CurlPath
    $probeArgs = @("-q", "-4", "-sS", "--max-time", "$TimeoutSec")
    if ($ProxyUrl) {
        $source = "上游 $ProxyUrl"
        $probeArgs += @("--noproxy", "", "--proxy", $ProxyUrl)
    } else {
        $source = "当前会话新子进程"
        $probeArgs += @("--noproxy", "*")
        if ($LauncherPath) {
            $source = "新启动壳"
            $program = $LauncherPath
            $probeArgs = @("--", $CurlPath) + $probeArgs
        }
    }
    $lastErr = "无响应"
    foreach ($url in @("https://api.country.is/", "https://icanhazip.com/")) {
        $box = @{ Ip = $null; Code = 0 }
        Invoke-XqWinTunProcess -NoEnv $true -Command {
            $global:LASTEXITCODE = 0
            $out = (& $program @probeArgs $url 2>&1 | Out-String).Trim()
            $box.Code = $LASTEXITCODE
            if ($LASTEXITCODE -eq 0) {
                $box.Ip = Extract-XqIpFromProbeOutput -Raw $out
            }
        }
        if ($box.Ip) { return $box.Ip }
        $lastErr = if ($box.Code -eq 0) { "无效 IP 响应" } else { "curl exit $($box.Code)" }
    }
    throw "$source 获取出口 IP 失败 ($lastErr)"
}

function Test-XqEndToEndProtection {
    param(
        [string]$LauncherPath,
        [Parameter(Mandatory)][string]$ProxyHost,
        [Parameter(Mandatory)][int]$ProxyPort,
        [int]$TimeoutSec = 6
    )
    Set-StrictMode -Off
    try {
        $systemCurl = Join-Path $env:SystemRoot 'System32\curl.exe'
        $curlPath = Resolve-XqWinTunApplication $(if ([IO.File]::Exists($systemCurl)) { $systemCurl } else { 'curl.exe' })
        $subject = if ($LauncherPath) { "新启动壳" } else { "当前会话新子进程" }
        $proxyIp = Get-XqProbeIp -CurlPath $curlPath -ProxyUrl "socks5://${ProxyHost}:${ProxyPort}" -TimeoutSec $TimeoutSec
        $tunIp   = Get-XqProbeIp -CurlPath $curlPath -LauncherPath $LauncherPath -TimeoutSec $TimeoutSec
        $sameIp = $tunIp -ceq $proxyIp
        $proxyParsed = $null
        $tunParsed = $null
        if ([Net.IPAddress]::TryParse($proxyIp, [ref]$proxyParsed) -and
            [Net.IPAddress]::TryParse($tunIp, [ref]$tunParsed) -and
            $proxyParsed.AddressFamily -eq $tunParsed.AddressFamily) {
            $sameIp = [Convert]::ToBase64String($proxyParsed.GetAddressBytes()) -ceq
                [Convert]::ToBase64String($tunParsed.GetAddressBytes())
        }
        if ($sameIp) {
            return [pscustomobject]@{
                Passed  = $true
                Status  = "PASS"
                Summary = ("PASS ({0}与上游 {1}:{2} 本次出口一致: {3})" -f $subject, $ProxyHost, $ProxyPort, (Format-XqMaskedIp $tunIp))
            }
        }
        $proxyParsed = [Net.IPAddress]::Parse($proxyIp)
        $tunParsed = [Net.IPAddress]::Parse($tunIp)
        $proxyFamily = if ($proxyParsed.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetworkV6) { 'IPv6' } else { 'IPv4' }
        $tunFamily = if ($tunParsed.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetworkV6) { 'IPv6' } else { 'IPv4' }
        $detail = if ($proxyFamily -ne $tunFamily) {
            "地址族不一致（上游 $proxyFamily、透明 $tunFamily）；本机透明探测使用 curl -4 通过 IPv4 连接，若透明出口为 IPv4 而上游出口为 IPv6，最可能是透明路径未经过上游"
        } else {
            '出口不一致'
        }
        return [pscustomobject]@{
            Passed  = $false
            Status  = "FAIL"
            Summary = ("FAIL ({0}实际出口 {1} != 上游 {2}:{3} 出口 {4}！{5}，可能存在 ETW 失效、规则丢失或静默直连)" -f $subject, (Format-XqMaskedIp $tunIp), $ProxyHost, $ProxyPort, (Format-XqMaskedIp $proxyIp), $detail)
        }
    } catch {
        return [pscustomobject]@{
            Passed  = $false
            Status  = "FAIL"
            Summary = ("FAIL ({0})" -f $_.Exception.Message)
        }
    }
}

function Invoke-XqWinTunProcess {
    param([scriptblock]$Command, [bool]$NoEnv, [hashtable]$Overrides = @{})

    if ($NoEnv) {
        # 显式指定的地区时区优先于 -NoEnv 清理的旧 TZ。
        foreach ($name in "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "TZ") {
            if (-not $Overrides.ContainsKey($name)) { $Overrides[$name] = $null }
        }
    }

    $saved = @{}
    try {
        foreach ($name in $Overrides.Keys) {
            $current = [Environment]::GetEnvironmentVariable($name)
            $value = $Overrides[$name]
            if ($current -ceq $value) { continue }
            $saved[$name] = $current
            # 传给 .NET 的 $null 会被转换为空串，用 NullString 明确删除环境变量。
            [Environment]::SetEnvironmentVariable($name, ($value ?? [NullString]::Value))
        }
        & $Command
    } finally {
        foreach ($name in $saved.Keys) {
            [Environment]::SetEnvironmentVariable($name, ($saved[$name] ?? [NullString]::Value))
        }
    }
}

function Get-XqRoutesFilePath {
    if (-not [string]::IsNullOrWhiteSpace($env:XQ_WINTUN_ROUTES_FILE)) {
        return $env:XQ_WINTUN_ROUTES_FILE
    }
    return (Join-Path $env:LOCALAPPDATA "xq-wintun\routes.json")
}

# 7 国地区预设（单一数据源）：US/UK 在 Node 与 Windows Python 下均精准；JP/DE/KR 切当地时区并保持英文终端避免 CLI 报错非英文。
$script:XqRegionOrder = @("US", "SG", "JP", "HK", "DE", "UK", "KR")
$script:XqRegionSpecs = @{
    US = [pscustomobject]@{ Zone = "Pacific Standard Time";   Tz = "PST8PDT";        Culture = "en-US"; UseLocalIfZoneMatch = $false }
    SG = [pscustomobject]@{ Zone = "Singapore Standard Time"; Tz = "Asia/Singapore"; Culture = "zh-SG"; UseLocalIfZoneMatch = $true  }
    JP = [pscustomobject]@{ Zone = "Tokyo Standard Time";     Tz = "Asia/Tokyo";     Culture = "en-US"; UseLocalIfZoneMatch = $false }
    HK = [pscustomobject]@{ Zone = "China Standard Time";     Tz = "Asia/Hong_Kong"; Culture = "zh-HK"; UseLocalIfZoneMatch = $false }
    DE = [pscustomobject]@{ Zone = "W. Europe Standard Time"; Tz = "Europe/Berlin";  Culture = "en-US"; UseLocalIfZoneMatch = $false }
    UK = [pscustomobject]@{ Zone = "GMT Standard Time";       Tz = "Europe/London";  Culture = "en-GB"; UseLocalIfZoneMatch = $false }
    KR = [pscustomobject]@{ Zone = "Korea Standard Time";     Tz = "Asia/Seoul";     Culture = "en-US"; UseLocalIfZoneMatch = $false }
}

function Get-XqDefaultRoutesConfig {
    return [pscustomobject]@{
        version        = 1
        defaultRoute   = ""
        implicitRoutes = $false
        controller     = [pscustomobject]@{
            mode              = "auto"
            clashVergeDataDir = ""
            httpUrl           = ""
            secret            = ""
        }
        routes     = @(
            [pscustomobject]@{ name = "us";     port = 17001; mode = "mihomo"; group = "美国出口";   region = "US" }
            [pscustomobject]@{ name = "sg";     port = 17002; mode = "mihomo"; group = "新加坡出口"; region = "SG" }
            [pscustomobject]@{ name = "jp";     port = 17003; mode = "mihomo"; group = "日本出口";   region = "JP" }
            [pscustomobject]@{ name = "hk";     port = 17004; mode = "mihomo"; group = "香港出口";   region = "HK" }
            [pscustomobject]@{ name = "de";     port = 17005; mode = "mihomo"; group = "德国出口";   region = "DE" }
            [pscustomobject]@{ name = "uk";     port = 17006; mode = "mihomo"; group = "英国出口";   region = "UK" }
            [pscustomobject]@{ name = "kr";     port = 17007; mode = "mihomo"; group = "韩国出口";   region = "KR" }
            [pscustomobject]@{ name = "v2rayn"; port = 16880; mode = "direct"; group = "";           region = "" }
        )
    }
}

function Test-XqRouteNameValid {
    param([string]$Name)
    return (-not [string]::IsNullOrWhiteSpace($Name)) -and ($Name -match '\A[A-Za-z0-9][A-Za-z0-9._-]{0,31}\z')
}

function Get-XqRoutesConfig {
    param(
        [string]$RoutesPath = (Get-XqRoutesFilePath),
        [AllowEmptyString()][string]$RoutesJson
    )
    Set-StrictMode -Off
    $defaultCfg = Get-XqDefaultRoutesConfig
    $inMemory = $PSBoundParameters.ContainsKey('RoutesJson')
    if ($inMemory) {
        if (-not $PSBoundParameters.ContainsKey('RoutesPath')) { $RoutesPath = 'routes.json' }
    } elseif (-not [IO.File]::Exists($RoutesPath)) {
        return $defaultCfg
    }
    try {
        $raw = if ($inMemory) { ([string]$RoutesJson).TrimStart([char]0xFEFF) } else { Get-Content -LiteralPath $RoutesPath -Raw -Encoding UTF8 -ErrorAction Stop }
        if ([string]::IsNullOrWhiteSpace($raw)) { return $defaultCfg }
        $parsed = ConvertFrom-Json -InputObject $raw -NoEnumerate -ErrorAction Stop
    } catch {
        throw "读取路由配置失败 ($RoutesPath): $($_.Exception.Message)"
    }
    if ($null -eq $parsed -or $parsed -is [array] -or $parsed -isnot [pscustomobject]) {
        throw "路由配置结构无效 ($RoutesPath): 顶层 JSON 必须为对象"
    }
    # 精简配置可只指定 controller，显式提供了 routes 时仍须通过完整校验。
    $implicitRoutes = -not $parsed.PSObject.Properties['routes']
    if ($implicitRoutes -and $parsed.controller -is [pscustomobject] -and
        -not ($parsed.PSObject.Properties.Name | Where-Object { $_ -notin 'version', 'controller', 'defaultRoute' })) {
        $parsed | Add-Member -NotePropertyName routes -NotePropertyValue $defaultCfg.routes
    }
    if (-not $parsed.PSObject.Properties['routes'] -or $parsed.routes -isnot [System.Array] -or $parsed.routes.Count -eq 0) {
        throw "路由配置结构无效 ($RoutesPath): 缺少非空 routes 数组"
    }
    $ctrl = [pscustomobject]@{
        mode              = if ($parsed.controller -and $parsed.controller.mode) { [string]$parsed.controller.mode } else { "auto" }
        clashVergeDataDir = if ($parsed.controller -and $parsed.controller.clashVergeDataDir) { [string]$parsed.controller.clashVergeDataDir } else { "" }
        httpUrl           = if ($parsed.controller -and $parsed.controller.httpUrl) { [string]$parsed.controller.httpUrl } else { "" }
        secret            = if ($parsed.controller -and $parsed.controller.secret) { [string]$parsed.controller.secret } else { "" }
    }
    $normRoutes = [System.Collections.Generic.List[object]]::new()
    $seenNames = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    $seenPorts = [System.Collections.Generic.HashSet[int]]::new()
    for ($ri = 0; $ri -lt $parsed.routes.Count; $ri++) {
        $r = $parsed.routes[$ri]
        if ($null -eq $r -or $r -isnot [pscustomobject]) {
            throw "路由配置结构无效 ($RoutesPath): routes[$ri] 不是有效对象"
        }
        $rName = if ($r.PSObject.Properties['name'] -and $r.name -is [string]) { $r.name.Trim() } else { "" }
        if (-not (Test-XqRouteNameValid -Name $rName)) {
            throw "路由配置结构无效 ($RoutesPath): routes[$ri].name 无效 ('$rName')"
        }
        $p = 0
        if (-not $r.PSObject.Properties['port'] -or -not [int]::TryParse([string]$r.port, [ref]$p) -or $p -lt 1 -or $p -gt 65535) {
            throw "路由配置结构无效 ($RoutesPath): routes[$ri].port 无效 ('$($r.port)')"
        }
        if (-not $seenNames.Add($rName)) {
            throw "路由配置结构无效 ($RoutesPath): 存在重复路由别名 '$rName'"
        }
        if (-not $seenPorts.Add($p)) {
            throw "路由配置结构无效 ($RoutesPath): 存在重复路由端口 $p"
        }
        $mode = if ([string]::Equals([string]$r.mode, "direct", [System.StringComparison]::OrdinalIgnoreCase)) { "direct" } else { "mihomo" }
        $grp = if ($mode -eq "mihomo" -and -not [string]::IsNullOrWhiteSpace([string]$r.group)) { [string]$r.group } else { "" }
        $reg = ""
        if ($r.region -and ([string]$r.region).ToUpperInvariant() -in $script:XqRegionOrder) {
            $reg = ([string]$r.region).ToUpperInvariant()
        }
        $normRoutes.Add([pscustomobject]@{
            name   = $rName
            port   = $p
            mode   = $mode
            group  = $grp
            region = $reg
        })
    }
    $defRoute = ""
    if ($parsed.defaultRoute -and (Test-XqRouteNameValid -Name ([string]$parsed.defaultRoute).Trim())) {
        $defRoute = ([string]$parsed.defaultRoute).Trim()
    }
    return [pscustomobject]@{
        version      = 1
        defaultRoute = $defRoute
        implicitRoutes = $implicitRoutes
        controller   = $ctrl
        routes       = @($normRoutes)
    }
}

function Save-XqRoutesConfig {
    param(
        [Parameter(Mandatory)]$RoutesConfig,
        [string]$RoutesPath = (Get-XqRoutesFilePath),
        [switch]$DefaultOnly
    )
    Set-StrictMode -Off
    $dir = Split-Path -Parent $RoutesPath
    if ($dir -and -not (Test-Path -LiteralPath $dir -PathType Container)) {
        New-Item -ItemType Directory -Path $dir -Force -ErrorAction Stop | Out-Null
    }
    $outRoutes = @()
    foreach ($r in @($RoutesConfig.routes)) {
        $outRoutes += [ordered]@{
            name   = [string]$r.name
            port   = [int]$r.port
            mode   = [string]$r.mode
            group  = if ([string]::IsNullOrWhiteSpace([string]$r.group)) { $null } else { [string]$r.group }
            region = if ([string]::IsNullOrWhiteSpace([string]$r.region)) { $null } else { ([string]$r.region).ToUpperInvariant() }
        }
    }
    $doc = [ordered]@{
        version      = 1
        defaultRoute = if ($RoutesConfig.defaultRoute) { [string]$RoutesConfig.defaultRoute } else { "" }
        controller   = [ordered]@{
            mode              = if ($RoutesConfig.controller -and $RoutesConfig.controller.mode) { [string]$RoutesConfig.controller.mode } else { "auto" }
            clashVergeDataDir = if ($RoutesConfig.controller -and $RoutesConfig.controller.clashVergeDataDir) { [string]$RoutesConfig.controller.clashVergeDataDir } else { "" }
            httpUrl           = if ($RoutesConfig.controller -and $RoutesConfig.controller.httpUrl) { [string]$RoutesConfig.controller.httpUrl } else { "" }
            secret            = if ($RoutesConfig.controller -and $RoutesConfig.controller.secret) { [string]$RoutesConfig.controller.secret } else { "" }
        }
        routes     = $outRoutes
    }
    if ($DefaultOnly -and $RoutesConfig.implicitRoutes) { $doc.Remove('routes') }
    $json = ConvertTo-Json -InputObject $doc -Depth 6
    $tmp = "$RoutesPath.$([guid]::NewGuid().ToString('N')).tmp"
    try {
        [IO.File]::WriteAllText($tmp, $json, [Text.UTF8Encoding]::new($false))
        Move-Item -LiteralPath $tmp -Destination $RoutesPath -Force -ErrorAction Stop
    } finally {
        Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    }
}

function Get-XqRouteLauncherPath {
    param(
        [Parameter(Mandatory)][int]$Port,
        [string]$BaseLauncherPath = (Join-Path $env:LOCALAPPDATA "xq-wintun\xq-tun-run.exe")
    )
    $baseDir = Split-Path -Parent $BaseLauncherPath
    return (Join-Path (Join-Path $baseDir "routes") ("xq-tun-run-{0}.exe" -f $Port))
}

# 按 Port 与 AppNames 包含对应槽位启动壳双重条件精确匹配 ProxiFyre 规则，防止同端口自定义规则误判导致静默直连。
function Find-XqSlotRule {
    param(
        [Parameter(Mandatory)]$ProxiFyreConfig,
        [Parameter(Mandatory)][int]$Port,
        [Parameter(Mandatory)][string]$BaseLauncherPath
    )
    Set-StrictMode -Off
    $slotLauncher = Get-XqRouteLauncherPath -Port $Port -BaseLauncherPath $BaseLauncherPath
    $matched = $null
    foreach ($r in @($ProxiFyreConfig.Rules)) {
        if ([int]$r.Port -ne $Port) { continue }
        $hasSlotApp = $false
        foreach ($app in @($r.AppNames)) {
            if ([string]::Equals([string]$app, $slotLauncher, [System.StringComparison]::OrdinalIgnoreCase)) {
                $hasSlotApp = $true
                break
            }
        }
        if ($hasSlotApp) {
            $matched = $r
            break
        }
    }
    return [pscustomobject]@{
        Rule         = $matched
        LauncherPath = $slotLauncher
    }
}

function ConvertFrom-XqYamlScalar {
    param([string]$Raw)
    if ($null -eq $Raw) { return "" }
    $s = $Raw.Trim()
    if ($s.Length -eq 0) { return "" }
    if ($s.StartsWith('"')) {
        $sb = [Text.StringBuilder]::new()
        for ($i = 1; $i -lt $s.Length; $i++) {
            $ch = $s[$i]
            if ($ch -eq '\' -and ($i + 1) -lt $s.Length) {
                $i++
                $nx = $s[$i]
                switch ($nx) {
                    'n' { [void]$sb.Append("`n") }
                    'r' { [void]$sb.Append("`r") }
                    't' { [void]$sb.Append("`t") }
                    default { [void]$sb.Append($nx) }
                }
            } elseif ($ch -eq '"') {
                break
            } else {
                [void]$sb.Append($ch)
            }
        }
        return $sb.ToString()
    }
    if ($s.StartsWith("'")) {
        $sb = [Text.StringBuilder]::new()
        for ($i = 1; $i -lt $s.Length; $i++) {
            $ch = $s[$i]
            if ($ch -eq "'" -and ($i + 1) -lt $s.Length -and $s[$i + 1] -eq "'") {
                [void]$sb.Append("'")
                $i++
            } elseif ($ch -eq "'") {
                break
            } else {
                [void]$sb.Append($ch)
            }
        }
        return $sb.ToString()
    }
    $hashIdx = $s.IndexOf(' #')
    if ($hashIdx -ge 0) { $s = $s.Substring(0, $hashIdx).TrimEnd() }
    elseif ($s.StartsWith('#')) { return "" }
    if ($s -ieq 'null' -or $s -eq '~') { return "" }
    return $s
}

function Format-XqControllerHttpUrl {
    param([string]$RawAddress)
    if ([string]::IsNullOrWhiteSpace($RawAddress)) { return "" }
    $v = $RawAddress.Trim().TrimEnd('/')
    if ($v.StartsWith(':')) { $v = "127.0.0.1$v" }
    elseif ($v -match '^0\.0\.0\.0:(\d+)$') { $v = "127.0.0.1:$($Matches[1])" }
    elseif ($v -match '^http://0\.0\.0\.0:(\d+)$') { $v = "http://127.0.0.1:$($Matches[1])" }
    elseif ($v -match '^https://0\.0\.0\.0:(\d+)$') { $v = "https://127.0.0.1:$($Matches[1])" }
    if ($v -notmatch '^https?://') { $v = "http://$v" }
    return $v
}

function Resolve-XqMihomoController {
    param($RoutesConfig = (Get-XqRoutesConfig))
    Set-StrictMode -Off
    if (-not [string]::IsNullOrWhiteSpace($env:XQ_WINTUN_MIHOMO_ENDPOINT)) {
        $ep = $env:XQ_WINTUN_MIHOMO_ENDPOINT.Trim()
        $sec = if ($null -ne $env:XQ_WINTUN_MIHOMO_SECRET) { $env:XQ_WINTUN_MIHOMO_SECRET } else { "" }
        if ($ep.StartsWith("pipe://", [System.StringComparison]::OrdinalIgnoreCase)) {
            return [pscustomobject]@{ Transport = "Pipe"; PipeName = $ep.Substring(7); BaseUrl = ""; Secret = $sec; Source = "env" }
        }
        if ($ep.StartsWith("\\.\pipe\", [System.StringComparison]::OrdinalIgnoreCase)) {
            return [pscustomobject]@{ Transport = "Pipe"; PipeName = $ep.Substring(9); BaseUrl = ""; Secret = $sec; Source = "env" }
        }
        return [pscustomobject]@{ Transport = "Http"; PipeName = ""; BaseUrl = (Format-XqControllerHttpUrl $ep); Secret = $sec; Source = "env" }
    }

    $ctrl = $RoutesConfig.controller
    if ($ctrl -and -not [string]::IsNullOrWhiteSpace($ctrl.httpUrl)) {
        return [pscustomobject]@{ Transport = "Http"; PipeName = ""; BaseUrl = (Format-XqControllerHttpUrl $ctrl.httpUrl); Secret = [string]$ctrl.secret; Source = "routes.json" }
    }

    $cvDir = if ($ctrl -and -not [string]::IsNullOrWhiteSpace($ctrl.clashVergeDataDir)) {
        $ctrl.clashVergeDataDir.Trim()
    } else {
        Join-Path $env:APPDATA "io.github.clash-verge-rev.clash-verge-rev"
    }
    $cvYaml = Join-Path $cvDir "clash-verge.yaml"
    if (Test-Path -LiteralPath $cvYaml -PathType Leaf) {
        try {
            $text = Get-Content -LiteralPath $cvYaml -Raw -Encoding UTF8 -ErrorAction Stop
            # 仅匹配水平空白 [ \t]*，防止空值键跨换行吞掉下一行配置。
            $pipeRaw = if ($text -match '(?m)^external-controller-pipe:[ \t]*([^\r\n]*)') { $Matches[1] } else { "" }
            $httpRaw = if ($text -match '(?m)^external-controller:[ \t]*([^\r\n]*)') { $Matches[1] } else { "" }
            $secRaw  = if ($text -match '(?m)^secret:[ \t]*([^\r\n]*)') { $Matches[1] } else { "" }
            $pipePath = ConvertFrom-XqYamlScalar $pipeRaw
            $httpCtrl = ConvertFrom-XqYamlScalar $httpRaw
            $secret   = ConvertFrom-XqYamlScalar $secRaw
            if ($pipePath -and $pipePath.StartsWith("\\.\pipe\", [System.StringComparison]::OrdinalIgnoreCase)) {
                return [pscustomobject]@{ Transport = "Pipe"; PipeName = $pipePath.Substring(9); BaseUrl = ""; Secret = $secret; Source = "clash-verge-pipe" }
            }
            if ($httpCtrl) {
                return [pscustomobject]@{ Transport = "Http"; PipeName = ""; BaseUrl = (Format-XqControllerHttpUrl $httpCtrl); Secret = $secret; Source = "clash-verge-http" }
            }
        } catch { }
    }
    return $null
}

function Invoke-XqMihomoApi {
    param(
        [ValidateSet("GET", "PUT", "POST", "DELETE")][string]$Method = "GET",
        [Parameter(Mandatory)][string]$Path,
        $BodyObject = $null,
        [int]$TimeoutMs = 3000,
        $Controller = $null
    )
    Set-StrictMode -Off
    if ($null -eq $Controller) { $Controller = Resolve-XqMihomoController }
    if ($null -eq $Controller) {
        throw "未检测到 Clash Verge Rev / Mihomo 控制接口。请确认 Clash Verge 已启动，或在 routes.json 中配置 controller.httpUrl。"
    }
    $relPath = if ($Path.StartsWith('/')) { $Path } else { "/$Path" }
    $bodyJson = if ($null -ne $BodyObject) { ConvertTo-Json -InputObject $BodyObject -Depth 6 -Compress } else { $null }
    $bodyBytes = [Text.Encoding]::UTF8.GetBytes([string]$bodyJson)

    if ($Controller.Transport -eq "Pipe") {
        $cts = [System.Threading.CancellationTokenSource]::new($TimeoutMs)
        $client = [System.IO.Pipes.NamedPipeClientStream]::new('.', $Controller.PipeName, [System.IO.Pipes.PipeDirection]::InOut, [System.IO.Pipes.PipeOptions]::Asynchronous)
        try {
            $client.Connect($TimeoutMs)
            $sb = [Text.StringBuilder]::new()
            [void]$sb.AppendFormat("{0} {1} HTTP/1.0`r`nHost: localhost`r`nConnection: close`r`n", $Method, $relPath)
            if (-not [string]::IsNullOrEmpty($Controller.Secret)) {
                [void]$sb.AppendFormat("Authorization: Bearer {0}`r`n", $Controller.Secret)
            }
            if ($bodyBytes.Length -gt 0) {
                [void]$sb.AppendFormat("Content-Type: application/json; charset=utf-8`r`nContent-Length: {0}`r`n", $bodyBytes.Length)
            }
            [void]$sb.Append("`r`n")
            $headerBytes = [Text.Encoding]::ASCII.GetBytes($sb.ToString())
            # .NET 8 中已完成的无返回值 Task 运行时类型为 Task<VoidTaskResult>，必须用 $null 丢弃避免污染 PowerShell 输出流。
            $null = $client.WriteAsync($headerBytes, 0, $headerBytes.Length, $cts.Token).GetAwaiter().GetResult()
            if ($bodyBytes.Length -gt 0) {
                $null = $client.WriteAsync($bodyBytes, 0, $bodyBytes.Length, $cts.Token).GetAwaiter().GetResult()
            }
            $null = $client.FlushAsync($cts.Token).GetAwaiter().GetResult()

            $ms = [IO.MemoryStream]::new()
            try {
                $buf = [byte[]]::new(8192)
                while ($true) {
                    $read = $client.ReadAsync($buf, 0, $buf.Length, $cts.Token).GetAwaiter().GetResult()
                    if ($read -le 0) { break }
                    $ms.Write($buf, 0, $read)
                }
                $rawBytes = $ms.ToArray()
            } finally {
                $ms.Dispose()
            }
        } catch [System.OperationCanceledException] {
            throw "Mihomo IPC 请求超时 (${TimeoutMs}ms): $Method $relPath"
        } finally {
            $client.Dispose()
            $cts.Dispose()
        }

        if ($rawBytes.Length -eq 0) { throw "Mihomo IPC 返回空响应: $Method $relPath" }
        $sepIdx = -1
        for ($i = 0; $i -le $rawBytes.Length - 4; $i++) {
            if ($rawBytes[$i] -eq 13 -and $rawBytes[$i + 1] -eq 10 -and $rawBytes[$i + 2] -eq 13 -and $rawBytes[$i + 3] -eq 10) {
                $sepIdx = $i
                break
            }
        }
        $headerText = if ($sepIdx -ge 0) { [Text.Encoding]::ASCII.GetString($rawBytes, 0, $sepIdx) } else { [Text.Encoding]::ASCII.GetString($rawBytes) }
        $firstLine = ($headerText -split "`r`n", 2)[0]
        $statusCode = 0
        if ($firstLine -match '^HTTP/\d\.\d\s+(\d{3})') { $statusCode = [int]$Matches[1] }
        $respBody = if ($sepIdx -ge 0 -and ($sepIdx + 4) -lt $rawBytes.Length) {
            [Text.Encoding]::UTF8.GetString($rawBytes, $sepIdx + 4, $rawBytes.Length - $sepIdx - 4)
        } else { "" }
        if ($statusCode -lt 200 -or $statusCode -ge 300) {
            throw "Mihomo API 返回 HTTP ${statusCode}: $($respBody.Trim())"
        }
        if ([string]::IsNullOrWhiteSpace($respBody)) { return $null }
        return (ConvertFrom-Json -InputObject $respBody -ErrorAction Stop)
    }

    # HTTP 模式显式禁用系统/环境变量代理，避免在 [TUN] 或显式代理窗口中被劫持。
    $handler = [System.Net.Http.HttpClientHandler]::new()
    $handler.UseProxy = $false
    $http = [System.Net.Http.HttpClient]::new($handler)
    $http.Timeout = [TimeSpan]::FromMilliseconds($TimeoutMs)
    try {
        $req = [System.Net.Http.HttpRequestMessage]::new([System.Net.Http.HttpMethod]::new($Method), "$($Controller.BaseUrl)$relPath")
        if (-not [string]::IsNullOrEmpty($Controller.Secret)) {
            $req.Headers.Authorization = [System.Net.Http.Headers.AuthenticationHeaderValue]::new("Bearer", $Controller.Secret)
        }
        if ($null -ne $bodyJson) {
            $req.Content = [System.Net.Http.StringContent]::new($bodyJson, [Text.Encoding]::UTF8, "application/json")
        }
        $resp = $http.SendAsync($req).GetAwaiter().GetResult()
        $respBody = $resp.Content.ReadAsStringAsync().GetAwaiter().GetResult()
        if (-not $resp.IsSuccessStatusCode) {
            throw "Mihomo API 返回 HTTP $([int]$resp.StatusCode): $($respBody.Trim())"
        }
        if ([string]::IsNullOrWhiteSpace($respBody)) { return $null }
        return (ConvertFrom-Json -InputObject $respBody -ErrorAction Stop)
    } finally {
        $http.Dispose()
        $handler.Dispose()
    }
}

function Resolve-XqMihomoNodeName {
    param(
        [Parameter(Mandatory)][string]$Query,
        [Parameter(Mandatory)][string[]]$Candidates,
        [string[]]$ExactOnlyCandidates = @()
    )
    $q = $Query.Trim()
    foreach ($c in @($Candidates) + @($ExactOnlyCandidates)) {
        if (-not [string]::IsNullOrWhiteSpace($c) -and [string]::Equals($c, $q, [System.StringComparison]::OrdinalIgnoreCase)) {
            return $c
        }
    }
    $matches = @($Candidates | Where-Object { $_.IndexOf($q, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 })
    if ($matches.Count -eq 1) { return $matches[0] }
    if ($matches.Count -gt 1) {
        throw "节点关键词 '$q' 匹配到多个候选: $($matches -join ', ')；请提供更精确的名称。"
    }
    throw "未找到匹配 '$q' 的节点。可用 xq_wintun route nodes 查看全部可选节点。"
}

function Resolve-XqRouteTarget {
    param(
        [string]$RouteName = "",
        [int]$RoutePort = 0,
        $RoutesConfig,
        $ProxiFyreConfig,
        [string]$BaseLauncherPath
    )
    Set-StrictMode -Off
    $matchedEntry = $null
    $targetPort = $RoutePort
    $displayName = ""

    if ($PSBoundParameters.ContainsKey('RouteName') -and $null -ne $RouteName -and $RouteName.Length -gt 0 -and [string]::IsNullOrWhiteSpace($RouteName)) {
        throw "路由别名不能为空白。"
    }
    if (-not [string]::IsNullOrWhiteSpace($RouteName)) {
        $matchedEntry = @($RoutesConfig.routes | Where-Object { $_.name -ieq $RouteName }) | Select-Object -First 1
        if (-not $matchedEntry) {
            $known = (@($RoutesConfig.routes | ForEach-Object { "$($_.name):$($_.port)" })) -join ', '
            throw "未知路由别名 '$RouteName'。已配置路由: $known"
        }
        $targetPort = [int]$matchedEntry.port
        $displayName = [string]$matchedEntry.name
    } elseif ($RoutePort -gt 0) {
        $matchedEntry = @($RoutesConfig.routes | Where-Object { [int]$_.port -eq $RoutePort }) | Select-Object -First 1
        $displayName = if ($matchedEntry) { [string]$matchedEntry.name } else { [string]$RoutePort }
    } else {
        return [pscustomobject]@{
            IsCustom     = $false
            Name         = ""
            Host         = $ProxiFyreConfig.Host
            Port         = [int]$ProxiFyreConfig.Port
            Endpoint     = $ProxiFyreConfig.Endpoint
            LauncherPath = $BaseLauncherPath
            Group        = ""
            DefaultRegion = ""
            Mode         = "default"
        }
    }

    $slotLauncher = Get-XqRouteLauncherPath -Port $targetPort -BaseLauncherPath $BaseLauncherPath
    $pfRule = @($ProxiFyreConfig.Rules | Where-Object {
        $_.Port -eq $targetPort -and (@($_.AppNames | Where-Object { [string]::Equals($_, $slotLauncher, [System.StringComparison]::OrdinalIgnoreCase) }).Count -gt 0)
    }) | Select-Object -First 1

    if ($pfRule) {
        $chosenLauncher = $slotLauncher
    } elseif ($ProxiFyreConfig.Port -eq $targetPort) {
        $pfRule = $ProxiFyreConfig.Rules[0]
        $chosenLauncher = $BaseLauncherPath
        # 显式 -Port 指向主启动壳时不写槽位标识，避免重载换端口后被当成已失效的槽位。
        $displayName = ""
    } else {
        throw "端口 $targetPort ($displayName) 尚未同步到 ProxiFyre 配置。请先执行: xq_wintun route sync-pf"
    }

    return [pscustomobject]@{
        IsCustom      = $true
        Name          = $displayName
        Host          = $pfRule.Host
        Port          = [int]$pfRule.Port
        Endpoint      = $pfRule.Endpoint
        LauncherPath  = $chosenLauncher
        Group         = if ($matchedEntry) { [string]$matchedEntry.group } else { "" }
        DefaultRegion = if ($matchedEntry) { [string]$matchedEntry.region } else { "" }
        Mode          = if ($chosenLauncher -eq $BaseLauncherPath) { "default" } elseif ($matchedEntry) { [string]$matchedEntry.mode } else { "direct" }
    }
}

function Get-XqSessionSlotPort {
    # 主会话也会记录启动时端口，只有槽位启动壳还会设置 XQ_WINTUN_ROUTE。
    $port = 0
    if ($env:XQ_WINTUN_ACTIVE -eq '1' -and $env:XQ_WINTUN_ROUTE -and
        [int]::TryParse($env:XQ_WINTUN_PORT, [ref]$port) -and $port -ge 1 -and $port -le 65535) {
        return $port
    }
    return 0
}

function Get-XqRouteNode {
    param($Target, $RoutesConfig)
    Set-StrictMode -Off
    $primary = $Target.Mode -eq 'default'
    if ($primary -and ($Target.Port -notin 3066,4066 -or $Target.Host -ne '127.0.0.1')) { return '' }
    if ($Target.Mode -eq 'direct') { return '' }
    $group = $Target.Group
    try {
        if ($null -eq $RoutesConfig) {
            $RoutesConfig = try { Get-XqRoutesConfig } catch { Get-XqDefaultRoutesConfig }
        }
        if ($primary) {
            # 3066 和 4066 与 us 槽位 (17001) 绑定同一个策略组。
            $usRoute = $RoutesConfig.routes | Where-Object { $_.port -eq 17001 -and $_.mode -eq 'mihomo' } | Select-Object -First 1
            $group = if ($usRoute -and $usRoute.group) { $usRoute.group } else { '美国出口' }
        } elseif ($Target.Mode -eq 'inherited') {
            # 别名和分组可在会话运行期间更改，以实际端口查询。
            $entry = $RoutesConfig.routes | Where-Object { $_.port -eq $Target.Port } | Select-Object -First 1
            if (-not $entry -or $entry.mode -ne 'mihomo') { return '' }
            $group = $entry.group
        }
        if (-not $group) { return '' }
        $ctrl = Resolve-XqMihomoController -RoutesConfig $RoutesConfig
        if (-not $ctrl) { return '' }
        $info = Invoke-XqMihomoApi -Method GET -Path ("/proxies/" + [Uri]::EscapeDataString($group)) -TimeoutMs 1000 -Controller $ctrl
        $blocked = $info.now -in 'REJECT', 'REJECT-DROP', 'COMPATIBLE'
        if ($primary) {
            # 过渡期同端口可能由 Karing 监听，仅在需要拒绝启动时核实归属。
            if (-not $blocked) { return '' }
            $listener = Get-NetTCPConnection -LocalPort $Target.Port -State Listen -ErrorAction Stop |
                Where-Object { $_.LocalAddress -in $Target.Host, '0.0.0.0', '::' } | Select-Object -First 1
            if (-not $listener -or (Get-Process -Id $listener.OwningProcess -ErrorAction Stop).ProcessName -notin 'mihomo','verge-mihomo','verge-mihomo-alpha') { return '' }
        }
    } catch {
        # 控制器可选，无法查询时沿用 SOCKS5 握手结果。
        return ''
    }
    if ($blocked) {
        throw "策略组 $group 当前为 $($info.now)，请在 Clash Verge 中为该组选择节点。"
    }
    return [string]$info.now
}

function Merge-XqProxiFyreRouteSlots {
    param(
        [Parameter(Mandatory)][string]$ConfigJson,
        [Parameter(Mandatory)]$RoutesConfig,
        [Parameter(Mandatory)][string]$BaseLauncherPath
    )
    Set-StrictMode -Off
    $cfg = ConvertFrom-Json -InputObject $ConfigJson -NoEnumerate -ErrorAction Stop
    if ($null -eq $cfg -or $cfg -is [array] -or -not $cfg.PSObject.Properties['proxies'] -or ($cfg.proxies -isnot [System.Array]) -or $cfg.proxies.Count -lt 1) {
        throw "当前 app-config.json 缺少有效的 proxies[0] 默认规则，无法合并槽位。"
    }
    $newProxies = [System.Collections.Generic.List[object]]::new()
    # 完整保留 proxies[0]（含用户自定义程序）与其他非受管规则
    $newProxies.Add($cfg.proxies[0])
    for ($i = 1; $i -lt $cfg.proxies.Count; $i++) {
        $r = $cfg.proxies[$i]
        $rid = if ($r -and $r.PSObject.Properties['id'] -and $r.id -is [string]) { $r.id } else { "" }
        if ($rid -cnotmatch '^(xq-slot-|xq-direct-)[0-9]+$') {
            $newProxies.Add($r)
        }
    }
    $seenPorts = [System.Collections.Generic.HashSet[int]]::new()
    foreach ($entry in @($RoutesConfig.routes)) {
        $p = [int]$entry.port
        if (-not $seenPorts.Add($p)) { continue }
        $slotLauncher = Get-XqRouteLauncherPath -Port $p -BaseLauncherPath $BaseLauncherPath
        $prefix = if ($entry.mode -eq "direct") { "xq-direct" } else { "xq-slot" }
        $newProxies.Add([ordered]@{
            id                       = "${prefix}-${p}"
            enabled                  = $true
            appNames                 = @($slotLauncher)
            includeChildren          = $true
            socks5ProxyEndpoint      = "127.0.0.1:${p}"
            socks5Transport          = "TCP"
            supportedProtocols       = @("TCP", "UDP")
            supportedAddressFamilies = @("IPv4")
        })
    }

    $excludes = [System.Collections.Generic.List[string]]::new()
    if ($cfg.PSObject.Properties['excludes'] -and $cfg.excludes -is [System.Array]) {
        foreach ($ex in $cfg.excludes) {
            if ($ex -is [string] -and -not [string]::IsNullOrWhiteSpace($ex)) { $excludes.Add($ex) }
        }
    }
    foreach ($reqEx in @("karingService.exe", "karing.exe", "verge-mihomo.exe", "verge-mihomo-alpha.exe", "mihomo.exe", "clash-verge.exe", "xray.exe", "v2rayN.exe")) {
        $exists = $false
        foreach ($ex in $excludes) {
            if ([string]::Equals($ex, $reqEx, [System.StringComparison]::OrdinalIgnoreCase)) { $exists = $true; break }
        }
        if (-not $exists) { $excludes.Add($reqEx) }
    }

    $outObj = [ordered]@{}
    foreach ($prop in $cfg.PSObject.Properties) {
        if ($prop.Name -eq 'proxies') {
            $outObj['proxies'] = @($newProxies)
        } elseif ($prop.Name -eq 'excludes') {
            $outObj['excludes'] = @($excludes)
        } else {
            $outObj[$prop.Name] = $prop.Value
        }
    }
    if (-not $outObj.Contains('excludes')) { $outObj['excludes'] = @($excludes) }
    return (ConvertTo-Json -InputObject $outObj -Depth 8)
}

function Sync-XqProxiFyreRoutes {
    param(
        [string]$ConfigPath = (Join-Path $env:ProgramFiles "ProxiFyre\app-config.json"),
        [string]$BaseLauncherPath = (Join-Path $env:LOCALAPPDATA "xq-wintun\xq-tun-run.exe"),
        [string]$RoutesPath = (Get-XqRoutesFilePath)
    )
    Set-StrictMode -Off
    if (-not (Test-Path -LiteralPath $BaseLauncherPath -PathType Leaf)) {
        throw "主启动壳不存在: $BaseLauncherPath，请先运行 install.ps1。"
    }
    if (-not (Test-Path -LiteralPath $ConfigPath -PathType Leaf)) {
        throw "ProxiFyre 配置文件不存在: $ConfigPath，请先运行 install.ps1。"
    }
    $routesCfg = Get-XqRoutesConfig -RoutesPath $RoutesPath
    if (-not (Test-Path -LiteralPath $RoutesPath -PathType Leaf)) {
        Save-XqRoutesConfig -RoutesConfig $routesCfg -RoutesPath $RoutesPath
    }

    # 1. 免 UAC 同步槽位启动壳副本（仅在缺失或哈希不同时复制）
    $routeDir = Join-Path (Split-Path -Parent $BaseLauncherPath) "routes"
    if (-not (Test-Path -LiteralPath $routeDir -PathType Container)) {
        New-Item -ItemType Directory -Path $routeDir -Force -ErrorAction Stop | Out-Null
    }
    $baseHash = (Get-FileHash -LiteralPath $BaseLauncherPath -Algorithm SHA256 -ErrorAction Stop).Hash
    $copiedCount = 0
    foreach ($entry in @($routesCfg.routes)) {
        $dst = Get-XqRouteLauncherPath -Port ([int]$entry.port) -BaseLauncherPath $BaseLauncherPath
        $needCopy = (-not (Test-Path -LiteralPath $dst -PathType Leaf)) -or ((Get-FileHash -LiteralPath $dst -Algorithm SHA256 -ErrorAction Stop).Hash -ne $baseHash)
        if ($needCopy) {
            Copy-Item -LiteralPath $BaseLauncherPath -Destination $dst -Force -ErrorAction Stop
            $copiedCount++
        }
    }

    # 2. 合并生成新版 app-config.json 并离线复验（记录原文件 SHA-256 供提权后防并发覆盖校验）
    $origBytes = [IO.File]::ReadAllBytes($ConfigPath)
    $origHash = [BitConverter]::ToString([Security.Cryptography.SHA256]::HashData($origBytes)).Replace('-', '')
    $oldRaw = [Text.Encoding]::UTF8.GetString($origBytes).TrimStart([char]0xFEFF)
    $mergedJson = Merge-XqProxiFyreRouteSlots -ConfigJson $oldRaw -RoutesConfig $routesCfg -BaseLauncherPath $BaseLauncherPath
    $mergedBytes = [Text.UTF8Encoding]::new($false).GetBytes($mergedJson)
    $stagedHash = [BitConverter]::ToString([Security.Cryptography.SHA256]::HashData($mergedBytes)).Replace('-', '')
    $tmpVerify = Join-Path ([IO.Path]::GetTempPath()) ("xq-sync-verify-{0}.json" -f [guid]::NewGuid().ToString('N'))
    try {
        [IO.File]::WriteAllBytes($tmpVerify, $mergedBytes)
        $verifyRes = Test-XqProxiFyreConfig -ConfigPath $tmpVerify -LauncherPath $BaseLauncherPath
        if (-not $verifyRes.Valid) {
            throw "合并后的配置未通过校验: $($verifyRes.Reason)"
        }
    } finally {
        Remove-Item -LiteralPath $tmpVerify -Force -ErrorAction SilentlyContinue
    }

    # 归一化比较，若槽位与排除项均已一致则免 UAC 返回
    $oldCanon = (ConvertFrom-Json -InputObject $oldRaw -NoEnumerate | ConvertTo-Json -Depth 8 -Compress)
    $newCanon = (ConvertFrom-Json -InputObject $mergedJson -NoEnumerate | ConvertTo-Json -Depth 8 -Compress)
    if ($oldCanon -ceq $newCanon) {
        Write-Host ("[OK] ProxiFyre 路由槽位已是最新（共 {0} 条代理规则，本次更新启动壳副本 {1} 个），无需 UAC 重载。" -f $verifyRes.RuleCount, $copiedCount) -ForegroundColor Green
        return
    }

    # 3. 单次 UAC 备份写入并重载服务：经 UTF-16LE Base64 -EncodedCommand 传递提权代码（零 .ps1 写进 %TEMP%），
    #    并在管理员上下文中同时复验临时载荷与磁盘原文件的 SHA-256，防止 UAC 等待期被篡改或并发覆盖。
    $gid = [guid]::NewGuid().ToString('N')
    $tmpJson = Join-Path ([IO.Path]::GetTempPath()) "xq-pf-sync-$gid.json"
    $escSrc = Escape-XqPsSingleQuoted $tmpJson
    $escDst = Escape-XqPsSingleQuoted $ConfigPath
    $coreCode = @"
`$Src = '$escSrc'
`$Dst = '$escDst'
`$ExpectedOrigHash = '$origHash'
`$ExpectedStagedHash = '$stagedHash'
"@ + "`n" + @'
$ErrorActionPreference = 'Stop'
function Restart-CheckedService {
    Restart-Service -Name 'ProxiFyreService' -Force -ErrorAction Stop
    $svc.WaitForStatus('Running', [TimeSpan]::FromSeconds(15))
    Start-Sleep -Milliseconds 400
    $svc.Refresh()
    if ($svc.Status -ne 'Running') { throw '服务未能保持 Running' }
}
$bytes = [IO.File]::ReadAllBytes($Src)
if ([BitConverter]::ToString([Security.Cryptography.SHA256]::HashData($bytes)).Replace('-', '') -ne $ExpectedStagedHash) { return 10 }
$lock = $null
$held = $false
$tmp = "$Dst.$([guid]::NewGuid().ToString('N')).tmp"
try {
    try { $lock = [Threading.Mutex]::new($false, 'Global\XqWinTunConfig_v1') }
    catch [UnauthorizedAccessException], [Threading.WaitHandleCannotBeOpenedException] { return 11 }
    try { $held = $lock.WaitOne(0) } catch [Threading.AbandonedMutexException] { $held = $true }
    if (-not $held) { return 11 }
    $oldBytes = [IO.File]::ReadAllBytes($Dst)
    if ([BitConverter]::ToString([Security.Cryptography.SHA256]::HashData($oldBytes)).Replace('-', '') -ne $ExpectedOrigHash) { return 12 }
    $svc = Get-Service -Name 'ProxiFyreService' -ErrorAction Stop
    if ($svc.Status -notin 'Running', 'Stopped') { return 13 }
    $wasRunning = $svc.Status -eq 'Running'
    # 已有历史备份时，等重载成功后再替换它。回滚失败则保留 .rollback 供恢复。
    $backup = "$Dst.bak"
    $deferBackup = [IO.File]::Exists($backup)
    $previous = if ($deferBackup) { "$tmp.rollback" } else { $backup }
    [IO.File]::WriteAllBytes($tmp, $bytes)
    [IO.File]::Replace($tmp, $Dst, $previous)
    try {
        if ($wasRunning) { Restart-CheckedService }
        if ($deferBackup) { [IO.File]::Replace($previous, $backup, [NullString]::Value) }
    } catch {
        try {
            if ((Get-FileHash -LiteralPath $Dst -Algorithm SHA256).Hash -ne $ExpectedStagedHash) { return 14 }
            if ($deferBackup) {
                [IO.File]::Replace($previous, $Dst, [NullString]::Value)
            } else {
                [IO.File]::WriteAllBytes($tmp, $oldBytes)
                [IO.File]::Replace($tmp, $Dst, [NullString]::Value)
            }
        } catch { return 15 }
        if ($wasRunning) {
            try { Restart-CheckedService } catch { return 16 }
        }
        return 17
    }
    return 0
} finally {
    Remove-Item -LiteralPath $tmp -Force -ErrorAction SilentlyContinue
    if ($held) { $lock.ReleaseMutex() }
    if ($lock) { $lock.Dispose() }
}
'@
    try {
        [IO.File]::WriteAllBytes($tmpJson, $mergedBytes)
        $code = Invoke-XqWinTunAdmin -Command $coreCode
        if ($code -ne 0) {
            $detail = switch ($code) {
                10 { '临时配置载荷 SHA-256 校验失败，已拒绝写入。' }
                11 { '配置锁已被占用或无法打开，请稍后重试。' }
                12 { '磁盘 app-config.json 在同步期间已被其他程序修改，已阻止覆盖。' }
                13 { '服务正在切换状态，请稍后重试。' }
                14 { '保存失败，配置又被修改，为避免覆盖已停止回滚。请检查 app-config.json 和 .rollback 或 .bak 备份。' }
                15 { '保存和配置回滚均失败，请检查 app-config.json 和 .rollback 或 .bak 备份。' }
                16 { '已恢复原配置，但服务恢复失败，请检查 ProxiFyreService。' }
                17 { '重载或备份更新失败，已恢复原配置和原服务状态。' }
                default { "请检查配置文件与服务状态 (exit code $code)" }
            }
            throw "同步槽位池到 ProxiFyre 失败: $detail"
        }
    } finally {
        Remove-Item -LiteralPath $tmpJson -Force -ErrorAction SilentlyContinue
    }
    Write-Host ("[OK] 已将 {0} 个路由槽位同步至 ProxiFyre (共 {1} 条规则，备份位于 {2}.bak)；后续切换节点与改别名均免 UAC。" -f @($routesCfg.routes).Count, $verifyRes.RuleCount, $ConfigPath) -ForegroundColor Green
}

function Get-XqTunPromptTag {
    param(
        [string]$RouteName = $env:XQ_WINTUN_ROUTE,
        [string]$Region = $env:XQ_WINTUN_REGION
    )
    if ($RouteName -and $Region) {
        if ([string]::Equals($RouteName, $Region, [System.StringComparison]::OrdinalIgnoreCase)) {
            return "TUN:$RouteName"
        }
        return "TUN:${RouteName}|${Region}"
    }
    if ($RouteName) { return "TUN:$RouteName" }
    if ($Region) { return "TUN:$Region" }
    return "TUN"
}

function Enter-XqWinTunSubShell {
    param(
        [string]$LauncherPath,
        [string]$ProxyHost,
        [int]$ProxyPort,
        [bool]$NoEnv,
        [ValidateSet("", "US", "SG", "JP", "HK", "DE", "UK", "KR")][string]$Region = "",
        [string]$RouteName = "",
        [string]$NodeLabel = ""
    )
    Set-StrictMode -Off
    $currentShell = Join-Path $PSHOME "pwsh.exe"
    $shellArgs = @("-NoLogo")
    $tunLabel = "[" + (Get-XqTunPromptTag -RouteName $RouteName -Region $Region) + "]"
    $regionBanner = ""

    $overrides = @{
        XQ_WINTUN_ROUTE = if ($RouteName) { $RouteName } else { $null }
        XQ_WINTUN_PORT  = [string]$ProxyPort
    }
    $savedTitle = $null
    try { $savedTitle = $Host.UI.RawUI.WindowTitle } catch { }

    try {
        if ($Region) {
            $spec = $script:XqRegionSpecs[$Region]
            $zone = $spec.Zone
            # Windows Python 和 Git 会误读带斜杠的 IANA 时区名；SG 本机已用新加坡时区时直接沿用系统值。
            $tzVal = if ($spec.UseLocalIfZoneMatch -and [TimeZoneInfo]::Local.Id -eq $zone) { $null } else { $spec.Tz }
            $culture = $spec.Culture
            $posixLocale = $culture.Replace("-", "_") + ".UTF-8"
            $overrides["TZ"] = $tzVal
            $overrides["LANG"] = $posixLocale
            $overrides["LC_ALL"] = $posixLocale
            $overrides["LC_CTYPE"] = $posixLocale
            $overrides["XQ_WINTUN_REGION"] = $Region
            $shellArgs += "-NoExit", "-Command", "[Globalization.CultureInfo]::CurrentCulture=[Globalization.CultureInfo]::CurrentUICulture=[Globalization.CultureInfo]::GetCultureInfo('$culture')"
            $now = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTimeOffset]::Now, $zone)
            $regionBanner = " | $zone | $culture | $($now.ToString('yyyy-MM-dd HH:mm:ss zzz'))"
        } else {
            $overrides["XQ_WINTUN_REGION"] = $null
        }
        try {
            if ($savedTitle -and $savedTitle -notmatch '^\[TUN(?:[:\-][^\]]+)?\]') {
                $Host.UI.RawUI.WindowTitle = "$tunLabel $savedTitle"
            }
        } catch { }

        $nodeText = if ($NodeLabel) { " [$NodeLabel]" } else { "" }
        Write-Host "[OK] 正在启动 $tunLabel 透明代理会话 -> ${ProxyHost}:${ProxyPort}${nodeText}${regionBanner} (输入 exit 返回原窗口)" -ForegroundColor Green
        Invoke-XqWinTunProcess -NoEnv $NoEnv -Overrides $overrides -Command {
            # 启动壳若在预检后消失，调用失败可能保留上一条命令的退出码。
            $global:LASTEXITCODE = 126
            & $LauncherPath "--" $currentShell @shellArgs
        }
        if ($LASTEXITCODE -in 126, 127) {
            Write-Host "[X] 启动壳返回退出码 $LASTEXITCODE，可能是 pwsh.exe 未能启动，也可能是子会话以该退出码结束。" -ForegroundColor Red
            return
        }
        $script:XqTrayShellCompleted = $true
        Write-Host "[OK] $tunLabel 子会话已结束，已返回原窗口。" -ForegroundColor DarkGray
    } finally {
        try { if ($null -ne $savedTitle) { $Host.UI.RawUI.WindowTitle = $savedTitle } } catch { }
    }
}

# 当处于 xq-tun-run 透明代理子进程树内时：按会话地区同步语言区域，并无损为提示符加上青色 [TUN]/[TUN:us]/[TUN:US] 前缀；服务未运行时改为红色 [-OFF]
if ($env:XQ_WINTUN_ACTIVE -eq "1") {
    if ($env:XQ_WINTUN_REGION -and $script:XqRegionSpecs.ContainsKey($env:XQ_WINTUN_REGION)) {
        $xqCulture = $script:XqRegionSpecs[$env:XQ_WINTUN_REGION].Culture
        [Globalization.CultureInfo]::CurrentCulture = [Globalization.CultureInfo]::GetCultureInfo($xqCulture)
        [Globalization.CultureInfo]::CurrentUICulture = [Globalization.CultureInfo]::CurrentCulture
        Remove-Variable -Name xqCulture -ErrorAction SilentlyContinue
    }
    $promptCmd = Get-Command -Name "prompt" -CommandType Function -ErrorAction SilentlyContinue
    if ($promptCmd -and $promptCmd.ScriptBlock -and $promptCmd.Definition -notmatch 'XqWinTunOrigPromptSb') {
        $global:XqWinTunOrigPromptSb = $promptCmd.ScriptBlock
        function global:prompt {
            $lastOk = $?
            # 先保存 $?，再关闭继承的严格模式，允许首次运行外部命令前读取 LASTEXITCODE。
            Set-StrictMode -Off
            $lastCode = $global:LASTEXITCODE
            $global:NVS_ORIGINAL_LASTEXECUTIONSTATUS = $lastOk
            $esc = [char]27
            try {
                $rendered = & $global:XqWinTunOrigPromptSb
            } finally {
                $global:NVS_ORIGINAL_LASTEXECUTIONSTATUS = $null
                $global:LASTEXITCODE = $lastCode
            }
            # 服务停止后透明代理失效，前缀要跟着变，不能只凭环境变量。
            $tag = Get-XqTunPromptTag
            $svc = Get-Service -Name "ProxiFyreService" -ErrorAction Ignore
            if ($svc -and $svc.Status -eq "Running") {
                return "${esc}[96m[${tag}]${esc}[0m $rendered"
            }
            return "${esc}[91m[${tag}-OFF]${esc}[0m $rendered"
        }
    }
}

function Get-XqMihomoProxiesSnapshot {
    param([Parameter(Mandatory)]$Controller)
    Set-StrictMode -Off
    $allResp = Invoke-XqMihomoApi -Method GET -Path '/proxies' -Controller $Controller
    $nodes = [hashtable]::new([System.StringComparer]::OrdinalIgnoreCase)
    $topNames = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::OrdinalIgnoreCase)
    $providerByNode = [hashtable]::new([System.StringComparer]::OrdinalIgnoreCase)
    if ($allResp -and $allResp.proxies) {
        foreach ($prop in $allResp.proxies.PSObject.Properties) {
            $nodes[$prop.Name] = $prop.Value
            [void]$topNames.Add($prop.Name)
        }
    }
    # Mihomo v1.19+ 中 proxy-providers 节点仅位于 /providers/proxies 下，需合并以获取节点类型、延迟历史及单节点测速路由。
    try {
        $provResp = Invoke-XqMihomoApi -Method GET -Path '/providers/proxies' -Controller $Controller
        if ($provResp -and $provResp.providers) {
            foreach ($pp in $provResp.providers.PSObject.Properties) {
                $pv = $pp.Value
                if (-not $pv -or [string]::Equals([string]$pv.vehicleType, 'Compatible', [System.StringComparison]::OrdinalIgnoreCase)) { continue }
                if (-not $pv.proxies) { continue }
                foreach ($item in @($pv.proxies)) {
                    if ($null -eq $item -or [string]::IsNullOrWhiteSpace([string]$item.name)) { continue }
                    $pName = [string]$item.name
                    if (-not $nodes.ContainsKey($pName)) { $nodes[$pName] = $item }
                    if (-not $providerByNode.ContainsKey($pName)) { $providerByNode[$pName] = $pp.Name }
                }
            }
        }
    } catch { }
    return [pscustomobject]@{
        Proxies        = $nodes
        TopNames       = $topNames
        ProviderByNode = $providerByNode
    }
}

# 一轮内先启动全部 curl，再按各自的截止时间收集。只设置子进程环境，避免干扰同一终端的其他任务。
function Invoke-XqExitProbes {
    param([object[]]$Probes)
    if (-not $Probes.Count) { return }
    $systemCurl = Join-Path $env:SystemRoot 'System32\curl.exe'
    $curlPath = Resolve-XqWinTunApplication $(if ([IO.File]::Exists($systemCurl)) { $systemCurl } else { 'curl.exe' })
    $timeoutSec = 6
    foreach ($url in 'https://api.country.is/', 'https://icanhazip.com/') {
        $running = [Collections.Generic.List[object]]::new()
        $clock = [Diagnostics.Stopwatch]::StartNew()
        try {
            foreach ($probe in $Probes) {
                if ($probe.ip) { continue }
                $start = [Diagnostics.ProcessStartInfo]::new($curlPath)
                $start.UseShellExecute = $false
                $start.CreateNoWindow = $true
                $start.RedirectStandardOutput = $true
                $start.RedirectStandardError = $true
                foreach ($key in 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'NO_PROXY', 'TZ') {
                    [void]$start.Environment.Remove($key)
                }
                if ($probe.launcher) {
                    $start.FileName = $probe.launcher
                    $start.ArgumentList.Add('--')
                    $start.ArgumentList.Add($curlPath)
                }
                foreach ($arg in '-q', '-4', '-sS', '--max-time', "$timeoutSec", '--noproxy') {
                    $start.ArgumentList.Add($arg)
                }
                if ($probe.proxy) {
                    $start.ArgumentList.Add('')
                    $start.ArgumentList.Add('--proxy')
                    $start.ArgumentList.Add($probe.proxy)
                } else {
                    $start.ArgumentList.Add('*')
                }
                $start.ArgumentList.Add($url)
                try {
                    $proc = [Diagnostics.Process]::Start($start)
                } catch {
                    # 例如启动壳在检查之后被移除。其余路径仍可独立验证。
                    continue
                }
                $job = @{
                    probe = $probe
                    proc = $proc
                    deadline = $clock.ElapsedMilliseconds + ($timeoutSec + 1) * 1000
                }
                $running.Add($job)
                $job.stdout = $proc.StandardOutput.ReadToEndAsync()
                $job.stderr = $proc.StandardError.ReadToEndAsync()
            }
            foreach ($job in $running) {
                $proc = $job.proc
                $remaining = [Math]::Max(0L, $job.deadline - $clock.ElapsedMilliseconds)
                if (-not $proc.WaitForExit([int]$remaining)) {
                    # 连同启动壳下的 curl 一起终止，不能对每个卡住的进程再等一轮超时。
                    try { $proc.Kill($true) } catch { }
                    continue
                }
                if ($proc.ExitCode -ne 0) { continue }
                $remaining = [Math]::Max(0L, $job.deadline - $clock.ElapsedMilliseconds)
                if (-not $job.stdout.Wait([int]$remaining)) { continue }
                $raw = $job.stdout.Result.Trim()
                $job.probe.ip = Extract-XqIpFromProbeOutput -Raw $raw
                if ($job.probe.ip -and $job.probe.proxy -and $raw.StartsWith('{') -and $url -eq 'https://api.country.is/') {
                    $country = (ConvertFrom-Json -InputObject $raw -ErrorAction Stop).country
                    if ($country -is [string] -and $country -match '^[A-Za-z]{2}$') {
                        $job.probe.country = $country.ToUpperInvariant()
                    }
                }
            }
        } finally {
            foreach ($job in $running) {
                try { if (-not $job.proc.HasExited) { $job.proc.Kill($true) } } catch { }
                $job.proc.Dispose()
            }
        }
    }
}

function Get-XqRouteVerification {
    param([string[]]$Names, [string]$ConfigPath, [string]$LauncherPath)
    Set-StrictMode -Off
    # 启动壳缺失时仍需读取上游，也不能让某个启动壳的缺失影响其他槽位。
    $cfg = Test-XqProxiFyreConfig -ConfigPath $ConfigPath -LauncherPath $LauncherPath -BeforeInstall
    $main = [pscustomobject]@{ name = 'main'; port = [int]$cfg.Port; region = '' }
    $routes = @($main)
    $file = Get-XqRoutesFilePath
    if ([IO.File]::Exists($file)) {
        $routes += (Get-XqRoutesConfig -RoutesPath $file).routes
    }
    if ($Names.Count) {
        $selected = [Collections.Generic.List[object]]::new()
        foreach ($name in $Names) {
            $route = $routes | Where-Object name -eq $name | Select-Object -First 1
            if (-not $route -and $name -match '^[0-9]+$') {
                $route = $routes | Where-Object { $_.port -and [string]$_.port -eq $name } | Select-Object -First 1
            }
            if (-not $route) { throw "未知自检目标 '$name'，请指定路由别名、端口或 main。" }
            if (-not $selected.Contains($route)) { $selected.Add($route) }
        }
        $routes = $selected
    }

    $svc = Get-Service -Name ProxiFyreService -ErrorAction SilentlyContinue
    $service = if ($svc) { [string]$svc.Status } else { 'Missing' }
    $inSession = $env:XQ_WINTUN_ACTIVE -eq '1'
    $slot = Get-XqSessionSlotPort
    $skip = if ($service -ne 'Running') {
        'ProxiFyreService 未运行'
    } elseif (-not $cfg.Valid) {
        'ProxiFyre 配置校验未通过'
    } elseif ($null -ne $cfg.ConfigWriteUtc -and (Test-XqConfigStale $cfg.ConfigWriteUtc (Get-XqServiceStartUtc))) {
        '磁盘配置尚未重载，请重载服务后复测'
    }
    $checks = foreach ($route in $routes) {
        $port = $route.port
        $isMain = $route -eq $main
        $slotMatch = if (-not $isMain) { Find-XqSlotRule -ProxiFyreConfig $cfg -Port $port -BaseLauncherPath $LauncherPath }
        $launcher = if ($isMain) { $LauncherPath } else { $slotMatch.LauncherPath }
        $proxyHost = if ($isMain) { [string]$cfg.Host } elseif ($slotMatch.Rule) { $slotMatch.Rule.Host } else { '127.0.0.1' }
        $expected = if ($route.region -eq 'UK') { 'GB' } else { $route.region }
        $current = if ($isMain) { -not $env:XQ_WINTUN_ROUTE } else { $slot -eq $port }
        $syncNote = if (-not $isMain -and -not $slotMatch.Rule) {
            '槽位未同步，请执行 xq_wintun route sync-pf'
        } elseif (-not [IO.File]::Exists($launcher)) {
            if ($isMain) { '主启动壳缺失，请重新安装' } else { '槽位启动壳缺失，请执行 xq_wintun route sync-pf' }
        }
        # 会话内的当前出口从自身进程树探测，不经启动壳。规则缺失时照常比对，静默直连会显示为出口不一致。
        $reason = if ($inSession -and -not $current) {
            '当前 [TUN] 会话只能自检本出口，请使用托盘自检或普通终端'
        } elseif ($skip) {
            $skip
        } elseif (-not $inSession) {
            $syncNote
        }
        # 上游与透明路径都先在本机解析探测域名。透明路径送入 ProxiFyre 的本来就是 IP，
        # 这里使用 socks5:// 保持两条路径的目标地址和地址族一致。
        $up = @{ proxy = "socks5://$($proxyHost):$port"; ip = ''; country = '' }
        $tun = @{ launcher = if (-not $inSession) { $launcher }; ip = '' }
        $notes = [Collections.Generic.List[string]]::new()
        if ($reason) { $notes.Add($reason) } elseif ($syncNote -and $inSession) { $notes.Add($syncNote) }
        @{
            name = $route.name; host = $proxyHost; port = $port; region = $route.region; expected = $expected
            up = $up; tun = $tun; upstream = 'SKIP'; reason = $reason; notes = $notes
        }
    }

    # 多个端口无响应时，避免逐个累加握手超时。只传递本脚本的函数定义，地址和端口始终按参数传入。
    $handshakeCode = ${function:Test-XqSocks5Upstream}.ToString()
    $checks | ForEach-Object -Parallel {
        if ($_.host -and $_.port) {
            $handshake = & ([scriptblock]::Create($using:handshakeCode)) -ProxyHost $_.host -ProxyPort $_.port
            $_.upstream = if ($handshake.Socks5Tcp -and $handshake.UdpAssociate) { 'PASS' } else { 'FAIL' }
        }
    } -ThrottleLimit 16

    # 按原顺序成对启动，保证上游和透明探测尽量使用同一时刻的节点。
    $probes = [Collections.Generic.List[object]]::new()
    foreach ($check in $checks) {
        if ($check.upstream -eq 'PASS') {
            $probes.Add($check.up)
            if (-not $check.reason) { $probes.Add($check.tun) }
        } elseif ($check.upstream -eq 'FAIL') {
            $check.notes.Add('上游 SOCKS5 握手或 UDP ASSOCIATE 失败，经此出口的连接会失败，不会回落直连')
        } else {
            $check.notes.Add('无法从配置读取主出口地址')
        }
    }
    Invoke-XqExitProbes -Probes $probes

    $targets = foreach ($check in $checks) {
        $notes = $check.notes
        $endToEnd = 'SKIP'
        if ($check.upstream -eq 'PASS') {
            if (-not $check.up.ip) {
                $check.upstream = 'FAIL'
                if (-not $check.reason -and $check.tun.ip) {
                    # 透明路径与显式上游走同一节点。上游查不到出口而透明路径能上网，说明流量很可能没有经过上游。
                    $endToEnd = 'FAIL'
                    $notes.Add('上游出口探测失败，透明路径却能访问公网，可能存在 ETW 失效、规则丢失或静默直连')
                } else {
                    $notes.Add('上游出口探测失败，跳过端到端比对')
                }
            } elseif (-not $check.reason) {
                if ($check.up.ip -eq $check.tun.ip) {
                    $endToEnd = 'PASS'
                } else {
                    $endToEnd = 'FAIL'
                    if ($check.tun.ip) {
                        $upFamily = if (([Net.IPAddress]::Parse($check.up.ip)).AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetworkV6) { 'IPv6' } else { 'IPv4' }
                        $tunFamily = if (([Net.IPAddress]::Parse($check.tun.ip)).AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetworkV6) { 'IPv6' } else { 'IPv4' }
                        if ($upFamily -ne $tunFamily) {
                            $notes.Add("上游出口为 $upFamily、透明出口为 $tunFamily，地址族不一致；本机透明探测使用 curl -4 通过 IPv4 连接，若透明出口为 IPv4 而上游出口为 IPv6，最可能是透明路径未经过上游，可能存在 ETW 失效、规则丢失或静默直连")
                        } else {
                            $notes.Add("出口不一致，可能存在 ETW 失效、规则丢失或静默直连")
                        }
                    } else {
                        $notes.Add('透明出口探测失败，可能存在 ETW 失效、规则丢失或静默直连')
                    }
                }
            }
        }
        $countryCheck = if (-not $check.expected) {
            'SKIP'
        } elseif (-not $check.up.country) {
            if ($check.up.ip) { $notes.Add('未能确定上游出口国家') }
            'UNKNOWN'
        } elseif ($check.expected -eq $check.up.country) {
            'PASS'
        } else {
            $notes.Add("出口国家与预期 $($check.expected) 不符，请使用 xq_wintun route set $($check.name) <节点> 切换节点")
            'FAIL'
        }
        # 端到端或国家检查失败为 FAIL，端到端通过为 PASS。上游不可用时匹配的连接直接失败、不会回落直连，
        # 属于可用性问题，与其他跳过比对的情况一样为 WARN；读不到上游地址为 SKIP。
        $result = if ('FAIL' -in $endToEnd, $countryCheck) {
            'FAIL'
        } elseif ($endToEnd -eq 'PASS') {
            'PASS'
        } elseif ($check.upstream -in 'PASS', 'FAIL') {
            'WARN'
        } else {
            'SKIP'
        }
        [pscustomobject]@{
            name = $check.name; host = $check.host; port = $check.port; region = $check.region
            expectedCountry = $check.expected; upstream = $check.upstream; upstreamIp = [string]$check.up.ip
            country = $check.up.country; tunIp = [string]$check.tun.ip; endToEnd = $endToEnd
            countryCheck = $countryCheck; result = $result; note = $notes -join '。'
        }
    }
    # 托盘 JSON v2。service 为服务状态或 Missing，inSession 为布尔值，targets 始终为上述对象数组。
    # port 为整数（未知为 0），IP 为完整 IPv4 或 IPv6，未知字符串为空。错误时返回 version、error。
    [pscustomobject]@{ version = 2; service = $service; inSession = $inSession; targets = @($targets) }
}

function Invoke-XqRouteVerify {
    param([string[]]$SubArgs, [string]$ConfigPath, [string]$LauncherPath)
    $json = $SubArgs -contains '-Json'
    $global:LASTEXITCODE = 1
    try {
        $ErrorActionPreference = 'Stop'
        if (-not $json) { Write-Host '正在检查上游、出口国家和 [TUN] 透明代理路径…' -ForegroundColor Cyan }
        $names = @($SubArgs | Select-Object -Skip 1 | Where-Object { $_ -ne '-Json' })
        $report = Get-XqRouteVerification -Names $names -ConfigPath $ConfigPath -LauncherPath $LauncherPath
        $failures = @($report.targets | Where-Object result -eq 'FAIL').Count
        if ($json) {
            ConvertTo-Json -InputObject $report -Depth 4 -Compress -EscapeHandling EscapeNonAscii
        } else {
            $rows = foreach ($t in $report.targets) {
                [pscustomobject]@{
                    '目标' = $t.name
                    '端口' = if ($t.port) { $t.port } else { '-' }
                    '地区' = if ($t.region) { $t.region } else { '-' }
                    '上游出口' = if ($t.upstreamIp) { Format-XqMaskedIp $t.upstreamIp } else { $t.upstream }
                    '国家' = if ($t.country) { $t.country } else { '-' }
                    '[TUN] 出口' = if ($t.tunIp) { Format-XqMaskedIp $t.tunIp } else { $t.endToEnd }
                    '国家校验' = $t.countryCheck
                    '结果' = $t.result
                    '说明' = $t.note
                }
            }
            Write-Host ($rows | Format-Table -AutoSize -Wrap | Out-String -Width 240).TrimEnd()
            $passed = @($report.targets | Where-Object result -eq 'PASS').Count
            $count = $report.targets.Count
            Write-Host "共 $count 个出口，通过 $passed，失败 $failures，警告或跳过 $($count - $passed - $failures)。"
        }
        $global:LASTEXITCODE = [int]($failures -gt 0)
    } catch {
        if ($json) {
            ConvertTo-Json -InputObject ([ordered]@{ version = 2; error = $_.Exception.Message }) -Compress -EscapeHandling EscapeNonAscii
        } else {
            Write-Host "[X] $($_.Exception.Message)" -ForegroundColor Red
        }
    }
}

function Invoke-XqRouteSubcommand {
    param(
        [string[]]$SubArgs,
        [string]$ConfigPath,
        [string]$LauncherPath
    )
    Set-StrictMode -Off
    $sub = if ($SubArgs.Count -ge 1) { $SubArgs[0].ToLowerInvariant() } else { "list" }
    if ($sub -eq 'verify') {
        Invoke-XqRouteVerify -SubArgs $SubArgs -ConfigPath $ConfigPath -LauncherPath $LauncherPath
        return
    }
    $routesCfg = Get-XqRoutesConfig
    switch ($sub) {
        "list" {
            $cfgCheck = Test-XqProxiFyreConfig -ConfigPath $ConfigPath -LauncherPath $LauncherPath -BeforeInstall
            $ctrl = Resolve-XqMihomoController -RoutesConfig $routesCfg
            $proxiesMap = $null
            $apiErr = $null
            if ($ctrl) {
                try {
                    $snap = Get-XqMihomoProxiesSnapshot -Controller $ctrl
                    $proxiesMap = $snap.Proxies
                } catch {
                    $apiErr = $_.Exception.Message
                }
            }
            Write-Host "=== xq_wintun 多路路由表 ===" -ForegroundColor Cyan
            if ($ctrl -and -not $apiErr) {
                $ctrlLabel = if ($ctrl.Transport -eq "Pipe") { "Named Pipe ($($ctrl.Source))" } else { "$($ctrl.BaseUrl) ($($ctrl.Source))" }
                Write-Host "  Mihomo 控制面 : 已连接 - $ctrlLabel" -ForegroundColor Green
            } else {
                Write-Host ("  Mihomo 控制面 : 未连接 ({0})" -f $(if ($apiErr) { $apiErr } else { "未发现 Clash Verge / Mihomo" })) -ForegroundColor Yellow
            }
            if ($routesCfg.defaultRoute) {
                $defObj = @($routesCfg.routes | Where-Object { $_.name -ieq $routesCfg.defaultRoute }) | Select-Object -First 1
                $defInfo = if ($defObj) {
                    $regPart = if ($defObj.region) { ", 默认地区=$($defObj.region)" } else { "" }
                    "$($defObj.name) (:$($defObj.port)$regPart)"
                } else { "$($routesCfg.defaultRoute) (未在路由表中找到)" }
                Write-Host "  默认 shell    : $defInfo（无参 xq_wintun shell 自动使用）" -ForegroundColor Cyan
            }
            $rows = foreach ($r in @($routesCfg.routes)) {
                $slotExe = Get-XqRouteLauncherPath -Port ([int]$r.port) -BaseLauncherPath $LauncherPath
                $pfSynced = $false
                if ($cfgCheck.Valid) {
                    $pfSynced = [bool](@($cfgCheck.Rules | Where-Object {
                        $_.Port -eq [int]$r.port -and (@($_.AppNames | Where-Object { [string]::Equals($_, $slotExe, [System.StringComparison]::OrdinalIgnoreCase) }).Count -gt 0)
                    }).Count -gt 0 -and (Test-Path -LiteralPath $slotExe -PathType Leaf))
                }
                $currentNode = "-"
                $delayText = "-"
                if ($r.mode -eq "direct") {
                    $currentNode = "混合端口 127.0.0.1:$($r.port)"
                } elseif ($proxiesMap -and $r.group -and $proxiesMap.ContainsKey($r.group)) {
                    $grpObj = $proxiesMap[$r.group]
                    $currentNode = [string]$grpObj.now
                    if ($currentNode -and $proxiesMap.ContainsKey($currentNode)) {
                        $nodeObj = $proxiesMap[$currentNode]
                        if ($nodeObj.history -and @($nodeObj.history).Count -gt 0) {
                            $lastDelay = @($nodeObj.history)[-1].delay
                            if ($lastDelay -gt 0) { $delayText = "${lastDelay}ms" }
                        }
                    }
                }
                [pscustomobject]@{
                    别名     = $r.name
                    端口     = $r.port
                    模式     = $r.mode
                    策略组   = if ($r.group) { $r.group } else { "-" }
                    当前节点 = $currentNode
                    延迟     = $delayText
                    默认地区 = if ($r.region) { $r.region } else { "-" }
                    PF同步   = if ($pfSynced) { "OK" } else { "未同步" }
                }
            }
            $rows | Format-Table -AutoSize | Out-String | Write-Host
            if (@($rows | Where-Object { $_.PF同步 -ne "OK" }).Count -gt 0) {
                Write-Host "  提示: 存在尚未同步到 ProxiFyre 的槽位，请执行一次: xq_wintun route sync-pf" -ForegroundColor Yellow
            }
        }

        "nodes" {
            $filter = if ($SubArgs.Count -ge 2) { $SubArgs[1] } else { "" }
            $ctrl = Resolve-XqMihomoController -RoutesConfig $routesCfg
            $snap = Get-XqMihomoProxiesSnapshot -Controller $ctrl
            $proxiesMap = $snap.Proxies
            $mihomoRoute = @($routesCfg.routes | Where-Object { $_.mode -eq "mihomo" -and $_.group }) | Select-Object -First 1
            $groupName = if ($mihomoRoute) { $mihomoRoute.group } else { "美国出口" }
            $candidates = if ($proxiesMap.ContainsKey($groupName)) {
                @($proxiesMap[$groupName].all)
            } else {
                @($proxiesMap.Keys)
            }
            if ($filter) {
                $candidates = @($candidates | Where-Object { $_.IndexOf($filter, [System.StringComparison]::OrdinalIgnoreCase) -ge 0 })
            }
            $rows = foreach ($name in $candidates) {
                $pObj = if ($proxiesMap.ContainsKey($name)) { $proxiesMap[$name] } else { $null }
                $lastDelay = "-"
                if ($pObj -and $pObj.history -and @($pObj.history).Count -gt 0) {
                    $d = @($pObj.history)[-1].delay
                    if ($d -gt 0) { $lastDelay = "${d}ms" }
                }
                [pscustomobject]@{
                    节点名 = $name
                    类型   = if ($pObj -and $pObj.type) { $pObj.type } else { "-" }
                    延迟   = $lastDelay
                }
            }
            Write-Host ("=== 可选上游节点 (共 {0} 项) ===" -f @($rows).Count) -ForegroundColor Cyan
            $rows | Format-Table -AutoSize | Out-String | Write-Host
        }

        "set" {
            if ($SubArgs.Count -lt 3) {
                Write-Host "[X] 用法: xq_wintun route set <路由别名|端口> <节点名或关键词>" -ForegroundColor Red
                return
            }
            $slotKey = $SubArgs[1]
            $nodeQuery = ($SubArgs[2..($SubArgs.Count - 1)] -join " ").Trim()
            $slotPort = 0
            $entry = if ([int]::TryParse($slotKey, [ref]$slotPort)) {
                @($routesCfg.routes | Where-Object { [int]$_.port -eq $slotPort }) | Select-Object -First 1
            } else {
                @($routesCfg.routes | Where-Object { $_.name -ieq $slotKey }) | Select-Object -First 1
            }
            if (-not $entry) {
                Write-Host "[X] 未找到路由 '$slotKey'。请运行 xq_wintun route list 查看。" -ForegroundColor Red
                return
            }
            if ($entry.mode -ne "mihomo" -or [string]::IsNullOrWhiteSpace($entry.group)) {
                Write-Host "[X] 路由 '$($entry.name)' (:$($entry.port)) 为外部混合端口模式，不能通过 Mihomo 切换上游节点。" -ForegroundColor Red
                return
            }
            $ctrl = Resolve-XqMihomoController -RoutesConfig $routesCfg
            $grpPath = "/proxies/" + [Uri]::EscapeDataString($entry.group)
            $grpInfo = Invoke-XqMihomoApi -Method GET -Path $grpPath -Controller $ctrl
            $resolved = Resolve-XqMihomoNodeName -Query $nodeQuery -Candidates @($grpInfo.all)
            $null = Invoke-XqMihomoApi -Method PUT -Path $grpPath -BodyObject @{ name = $resolved } -Controller $ctrl
            Write-Host ("[OK] 已热切换路由 {0} (127.0.0.1:{1}, {2}) -> {3} (免 UAC，立即生效)" -f $entry.name, $entry.port, $entry.group, $resolved) -ForegroundColor Green
        }

        "ping" {
            $target = if ($SubArgs.Count -ge 2) { ($SubArgs[1..($SubArgs.Count - 1)] -join " ").Trim() } else { "all" }
            $testUrl = [Uri]::EscapeDataString("https://www.gstatic.com/generate_204")
            if ($target -ieq "all") {
                $ctrl = Resolve-XqMihomoController -RoutesConfig $routesCfg
                $mihomoRoute = @($routesCfg.routes | Where-Object { $_.mode -eq "mihomo" -and $_.group }) | Select-Object -First 1
                $groupName = if ($mihomoRoute) { $mihomoRoute.group } else { "美国出口" }
                $grpDelayPath = "/group/{0}/delay?url={1}&timeout=5000" -f [Uri]::EscapeDataString($groupName), $testUrl
                $res = Invoke-XqMihomoApi -Method GET -Path $grpDelayPath -TimeoutMs 10000 -Controller $ctrl
                $rows = foreach ($prop in $res.PSObject.Properties) {
                    [pscustomobject]@{ 节点名 = $prop.Name; 延迟ms = [int]$prop.Value }
                }
                Write-Host ("=== 并发测速结果 ({0} 项在线) ===" -f @($rows).Count) -ForegroundColor Cyan
                ($rows | Sort-Object 延迟ms) | Format-Table -AutoSize | Out-String | Write-Host
            } else {
                # 既支持传路由别名/端口（含外部混合端口如 v2rayn），也支持传 Mihomo 节点名/关键词。
                $entry = @($routesCfg.routes | Where-Object { $_.name -ieq $target -or [string]$_.port -eq $target }) | Select-Object -First 1
                if ($entry -and $entry.mode -eq "direct") {
                    $sw = [Diagnostics.Stopwatch]::StartNew()
                    $probe = Test-XqSocks5Upstream -ProxyHost "127.0.0.1" -ProxyPort ([int]$entry.port) -TimeoutMs 3000
                    $sw.Stop()
                    if ($probe.Socks5Tcp -and $probe.UdpAssociate) {
                        Write-Host ("[OK] {0} (127.0.0.1:{1}) 混合端口 SOCKS5+UDP 握手正常: {2} ms (relay={3})" -f $entry.name, $entry.port, $sw.ElapsedMilliseconds, $probe.RelayEndpoint) -ForegroundColor Green
                    } else {
                        Write-Host ("[!] {0} (127.0.0.1:{1}) 混合端口探测失败: {2}" -f $entry.name, $entry.port, $probe.Error) -ForegroundColor Yellow
                    }
                    return
                }
                $ctrl = Resolve-XqMihomoController -RoutesConfig $routesCfg
                $snap = Get-XqMihomoProxiesSnapshot -Controller $ctrl
                $proxiesMap = $snap.Proxies
                $nodeName = $null
                if ($entry -and $entry.mode -eq "mihomo" -and $entry.group -and $proxiesMap.ContainsKey($entry.group)) {
                    $nodeName = [string]$proxiesMap[$entry.group].now
                } else {
                    $mihomoRoute = @($routesCfg.routes | Where-Object { $_.mode -eq "mihomo" -and $_.group }) | Select-Object -First 1
                    $groupName = if ($mihomoRoute) { $mihomoRoute.group } else { "美国出口" }
                    if ($proxiesMap.ContainsKey($groupName)) {
                        $cands = @($proxiesMap[$groupName].all)
                        $exactOnly = @($snap.TopNames)
                    } else {
                        $cands = @($proxiesMap.Keys)
                        $exactOnly = @()
                    }
                    $nodeName = Resolve-XqMihomoNodeName -Query $target -Candidates $cands -ExactOnlyCandidates $exactOnly
                }
                $delayPath = if ((-not $snap.TopNames.Contains($nodeName)) -and $snap.ProviderByNode.ContainsKey($nodeName)) {
                    "/providers/proxies/{0}/{1}/healthcheck?url={2}&timeout=5000" -f [Uri]::EscapeDataString($snap.ProviderByNode[$nodeName]), [Uri]::EscapeDataString($nodeName), $testUrl
                } else {
                    "/proxies/{0}/delay?url={1}&timeout=5000" -f [Uri]::EscapeDataString($nodeName), $testUrl
                }
                try {
                    $dRes = Invoke-XqMihomoApi -Method GET -Path $delayPath -TimeoutMs 7000 -Controller $ctrl
                    Write-Host ("[OK] {0} 延迟: {1} ms" -f $nodeName, $dRes.delay) -ForegroundColor Green
                } catch {
                    Write-Host ("[!] {0} 测速超时或不可达: {1}" -f $nodeName, $_.Exception.Message) -ForegroundColor Yellow
                }
            }
        }

        "alias" {
            if ($SubArgs.Count -lt 3) {
                Write-Host "[X] 用法: xq_wintun route alias <旧别名|端口> <新别名> [-Region US|SG|JP|HK|DE|UK|KR|none]" -ForegroundColor Red
                return
            }
            $oldKey = $SubArgs[1]
            $newAlias = $SubArgs[2].Trim()
            if (-not (Test-XqRouteNameValid -Name $newAlias)) {
                Write-Host "[X] 别名无效: '$newAlias'（仅允许字母/数字开头，含字母、数字、.、_、-，最多 32 字符）。" -ForegroundColor Red
                return
            }
            $setRegion = $false
            $newRegion = ""
            for ($i = 3; $i -lt $SubArgs.Count; $i++) {
                if ($SubArgs[$i] -ieq "-Region" -and ($i + 1) -lt $SubArgs.Count) {
                    $i++
                    $rv = $SubArgs[$i].ToUpperInvariant()
                    if ($rv -in $script:XqRegionOrder) { $newRegion = $rv; $setRegion = $true }
                    elseif ($rv -in @("NONE", "NULL", "-")) { $newRegion = ""; $setRegion = $true }
                    else { Write-Host "[X] -Region 仅支持 US、SG、JP、HK、DE、UK、KR 或 none。" -ForegroundColor Red; return }
                } else {
                    Write-Host "[X] 用法: xq_wintun route alias <旧别名|端口> <新别名> [-Region US|SG|JP|HK|DE|UK|KR|none]" -ForegroundColor Red
                    return
                }
            }
            $oldPort = 0
            $targetEntry = if ([int]::TryParse($oldKey, [ref]$oldPort)) {
                @($routesCfg.routes | Where-Object { [int]$_.port -eq $oldPort }) | Select-Object -First 1
            } else {
                @($routesCfg.routes | Where-Object { $_.name -ieq $oldKey }) | Select-Object -First 1
            }
            if (-not $targetEntry) {
                Write-Host "[X] 未找到路由 '$oldKey'。" -ForegroundColor Red
                return
            }
            $dup = @($routesCfg.routes | Where-Object { $_ -ne $targetEntry -and $_.name -ieq $newAlias })
            if ($dup.Count -gt 0) {
                Write-Host "[X] 别名 '$newAlias' 已被端口 $($dup[0].port) 使用。" -ForegroundColor Red
                return
            }
            $prevName = $targetEntry.name
            $targetEntry.name = $newAlias
            if ($setRegion) { $targetEntry.region = $newRegion }
            if ($routesCfg.defaultRoute -and $routesCfg.defaultRoute -ieq $prevName) {
                $routesCfg.defaultRoute = $newAlias
            }
            Save-XqRoutesConfig -RoutesConfig $routesCfg
            $regInfo = if ($targetEntry.region) { "，默认地区=$($targetEntry.region)" } else { "" }
            Write-Host ("[OK] 已将端口 {0} 的别名由 '{1}' 更新为 '{2}'{3}（免 UAC，立即生效）。" -f $targetEntry.port, $prevName, $newAlias, $regInfo) -ForegroundColor Green
        }

        "default" {
            if ($SubArgs.Count -lt 2) {
                if ($routesCfg.defaultRoute) {
                    Write-Host ("当前无参 xq_wintun shell 默认路由: {0}（清空请运行 xq_wintun route default none）" -f $routesCfg.defaultRoute) -ForegroundColor Cyan
                } else {
                    Write-Host "当前无参 xq_wintun shell 使用 ProxiFyre 主出口（未指定默认路由槽位；可运行 xq_wintun route default us 绑定）。" -ForegroundColor Cyan
                }
                return
            }
            $val = $SubArgs[1].Trim()
            if ($val -in @("none", "null", "-", "off", "clear")) {
                $routesCfg.defaultRoute = ""
                Save-XqRoutesConfig -RoutesConfig $routesCfg -DefaultOnly
                Write-Host "[OK] 已清除默认 shell 路由；无参 xq_wintun shell 将恢复走 ProxiFyre 主出口（免 UAC，立即生效）。" -ForegroundColor Green
                return
            }
            $slotPort = 0
            $targetEntry = if ([int]::TryParse($val, [ref]$slotPort)) {
                @($routesCfg.routes | Where-Object { [int]$_.port -eq $slotPort }) | Select-Object -First 1
            } else {
                @($routesCfg.routes | Where-Object { $_.name -ieq $val }) | Select-Object -First 1
            }
            if (-not $targetEntry) {
                Write-Host "[X] 未找到路由 '$val'。请运行 xq_wintun route list 查看。" -ForegroundColor Red
                return
            }
            $routesCfg.defaultRoute = $targetEntry.name
            Save-XqRoutesConfig -RoutesConfig $routesCfg -DefaultOnly
            $regNote = if ($targetEntry.region) { "，并自动应用默认地区 $($targetEntry.region)" } else { "" }
            Write-Host ("[OK] 已将无参 xq_wintun shell 默认路由设为 '{0}' (127.0.0.1:{1}{2})（免 UAC，立即生效）。" -f $targetEntry.name, $targetEntry.port, $regNote) -ForegroundColor Green
        }

        "refresh" {
            $ctrl = Resolve-XqMihomoController -RoutesConfig $routesCfg
            $provs = Invoke-XqMihomoApi -Method GET -Path '/providers/proxies' -Controller $ctrl
            $httpProvs = @()
            foreach ($prop in $provs.providers.PSObject.Properties) {
                if ($prop.Value.vehicleType -eq "HTTP") { $httpProvs += $prop.Name }
            }
            if ($httpProvs.Count -eq 0) {
                Write-Host "[!] 当前 Mihomo 配置中没有可刷新的 HTTP 订阅提供者。" -ForegroundColor Yellow
                return
            }
            foreach ($pn in $httpProvs) {
                $null = Invoke-XqMihomoApi -Method PUT -Path ("/providers/proxies/" + [Uri]::EscapeDataString($pn)) -TimeoutMs 15000 -Controller $ctrl
                Write-Host "[OK] 已刷新订阅提供者: $pn" -ForegroundColor Green
            }
        }

        "sync-pf" {
            Sync-XqProxiFyreRoutes -ConfigPath $ConfigPath -BaseLauncherPath $LauncherPath
        }

        default {
            Write-Host "[X] 未知 route 子命令 '$sub'。可用: list | nodes | set | ping | verify | alias | default | refresh | sync-pf" -ForegroundColor Red
        }
    }
}

function xq_wintun {
    # 仅在命令及其子作用域关闭严格模式，避免调用方的设置使策略组检查失效。
    Set-StrictMode -Off
    # 原生 $args 解析，确保 xq_wintun run/start 后的子命令 -flag 不被 PowerShell 误拦截
    $Action = if ($args.Count -ge 1) { ([string]$args[0]).ToLowerInvariant() } else { "status" }
    if ($Action -notin @("status", "on", "off", "ui", "tray", "route", "shell", "run", "start")) {
        Write-Host "[X] 未知子命令 '$Action'。可用: on | off | status | ui | route | shell | run | start" -ForegroundColor Red
        return
    }

    $launcher = Join-Path $env:LOCALAPPDATA "xq-wintun\xq-tun-run.exe"
    $trayExe  = Join-Path $env:LOCALAPPDATA "xq-wintun\xq-tun-tray.exe"
    $cfgPath  = Join-Path $env:ProgramFiles "ProxiFyre\app-config.json"

    if ($Action -eq "route") {
        $subArgs = if ($args.Count -gt 1) { @($args[1..($args.Count - 1)] | ForEach-Object { [string]$_ }) } else { @() }
        try {
            Invoke-XqRouteSubcommand -SubArgs $subArgs -ConfigPath $cfgPath -LauncherPath $launcher
        } catch {
            Write-Host "[X] $($_.Exception.Message)" -ForegroundColor Red
        }
        return
    }

    $NoEnv = $false
    $VerifyE2E = $false
    $Region = ""
    $NoRegion = $false
    $RouteName = ""
    $RoutePort = 0
    $CommandArgs = @()

    if ($Action -in @("run", "start")) {
        if ($Action -eq "run") { $global:LASTEXITCODE = 1 }
        $idx = 1
        while ($idx -lt $args.Count) {
            $tok = [string]$args[$idx]
            if ($tok -ieq "-NoEnv") {
                $NoEnv = $true
                $idx++
            } elseif ($tok -ieq "-Route") {
                if (($idx + 1) -ge $args.Count -or [string]::IsNullOrWhiteSpace([string]$args[$idx + 1])) {
                    Write-Host "[X] -Route 缺少有效的路由别名。用法: xq_wintun $Action [-Route <别名> | -Port <端口>] [-NoEnv] <cmd>" -ForegroundColor Red
                    return
                }
                if ($RouteName -or $RoutePort -gt 0) {
                    Write-Host "[X] -Route 与 -Port 互斥，且只能指定一次。" -ForegroundColor Red
                    return
                }
                $RouteName = ([string]$args[$idx + 1]).Trim()
                $idx += 2
            } elseif ($tok -ieq "-Port") {
                if (($idx + 1) -ge $args.Count) {
                    Write-Host "[X] -Port 缺少端口号。用法: xq_wintun $Action [-Route <别名> | -Port <端口>] [-NoEnv] <cmd>" -ForegroundColor Red
                    return
                }
                if ($RouteName -or $RoutePort -gt 0) {
                    Write-Host "[X] -Route 与 -Port 互斥，且只能指定一次。" -ForegroundColor Red
                    return
                }
                $parsedPort = 0
                if (-not [int]::TryParse([string]$args[$idx + 1], [ref]$parsedPort) -or $parsedPort -lt 1 -or $parsedPort -gt 65535) {
                    Write-Host "[X] 无效端口号: '$($args[$idx + 1])'（需为 1..65535 整数）。" -ForegroundColor Red
                    return
                }
                $RoutePort = $parsedPort
                $idx += 2
            } elseif ($tok -eq "--") {
                $idx++
                break
            } else {
                break
            }
        }
        if ($idx -lt $args.Count) {
            $CommandArgs = @($args[$idx..($args.Count - 1)] | ForEach-Object { [string]$_ })
        }
    } elseif ($Action -eq "shell") {
        for ($i = 1; $i -lt $args.Count; $i++) {
            $tok = [string]$args[$i]
            if ($tok -ieq "-NoEnv") {
                $NoEnv = $true
            } elseif ($tok -ieq "-NoRegion") {
                $NoRegion = $true
            } elseif ($tok.StartsWith("-") -and $tok.Length -gt 1 -and $script:XqRegionSpecs.ContainsKey($tok.Substring(1).ToUpperInvariant())) {
                $candReg = $tok.Substring(1).ToUpperInvariant()
                if ($Region) {
                    Write-Host "[X] -$Region 与 -$candReg 互斥，一次只能指定一个地区。" -ForegroundColor Red
                    return
                }
                $Region = $candReg
            } elseif ($tok -ieq "-Route") {
                if (($i + 1) -ge $args.Count -or [string]::IsNullOrWhiteSpace([string]$args[$i + 1])) {
                    Write-Host "[X] -Route 缺少有效的路由别名。用法: xq_wintun shell [-Route <别名> | -Port <端口>] [-US|-SG|-JP|-HK|-DE|-UK|-KR|-NoRegion] [-NoEnv]" -ForegroundColor Red
                    return
                }
                if ($RouteName -or $RoutePort -gt 0) {
                    Write-Host "[X] -Route 与 -Port 互斥，且只能指定一次。" -ForegroundColor Red
                    return
                }
                $i++
                $RouteName = ([string]$args[$i]).Trim()
            } elseif ($tok -ieq "-Port") {
                if (($i + 1) -ge $args.Count) {
                    Write-Host "[X] -Port 缺少端口号。用法: xq_wintun shell [-Route <别名> | -Port <端口>] [-US|-SG|-JP|-HK|-DE|-UK|-KR|-NoRegion] [-NoEnv]" -ForegroundColor Red
                    return
                }
                if ($RouteName -or $RoutePort -gt 0) {
                    Write-Host "[X] -Route 与 -Port 互斥，且只能指定一次。" -ForegroundColor Red
                    return
                }
                $i++
                $parsedPort = 0
                if (-not [int]::TryParse([string]$args[$i], [ref]$parsedPort) -or $parsedPort -lt 1 -or $parsedPort -gt 65535) {
                    Write-Host "[X] 无效端口号: '$($args[$i])'（需为 1..65535 整数）。" -ForegroundColor Red
                    return
                }
                $RoutePort = $parsedPort
            } else {
                Write-Host "[X] 用法: xq_wintun shell [-Route <别名> | -Port <端口>] [-US|-SG|-JP|-HK|-DE|-UK|-KR|-NoRegion] [-NoEnv]" -ForegroundColor Red
                return
            }
        }
        if ($Region -and $NoRegion) {
            Write-Host "[X] -NoRegion 不能与 -$Region 同时指定。" -ForegroundColor Red
            return
        }
    } elseif ($Action -eq "status") {
        for ($i = 1; $i -lt $args.Count; $i++) {
            $tok = [string]$args[$i]
            if ($tok -ieq "-Verify") {
                $VerifyE2E = $true
            } else {
                Write-Host "[X] 用法: xq_wintun status [-Verify]" -ForegroundColor Red
                return
            }
        }
    } elseif ($args.Count -gt 1) {
        Write-Host "[X] 用法: xq_wintun $Action (该子命令不接受额外参数；进入透明代理会话请用 xq_wintun shell)" -ForegroundColor Red
        return
    }

    switch ($Action) {
        "status" {
            $cfgCheck = Test-XqProxiFyreConfig -ConfigPath $cfgPath -LauncherPath $launcher
            $handshake = if ($cfgCheck.Valid) {
                $upCheck = Test-XqSocks5Upstream -ProxyHost $cfgCheck.Host -ProxyPort $cfgCheck.Port
                if ($upCheck.Socks5Tcp -and $upCheck.UdpAssociate) {
                    "PASS ($($cfgCheck.Endpoint) SOCKS5 认证与 UDP ASSOCIATE, relay=$($upCheck.RelayEndpoint)，未测试公网)"
                } else {
                    "FAIL ($($cfgCheck.Endpoint)) - $($upCheck.Error)"
                }
            } else {
                "SKIP (配置校验未通过)"
            }

            $ndis = Get-Service -Name "NDISRD" -ErrorAction SilentlyContinue
            $svc  = Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue
            $pxf  = Get-Service -Name "ProxifierDrv" -ErrorAction SilentlyContinue
            $trayProc = Get-XqSessionProcess -Name "xq-tun-tray" | Select-Object -First 1
            $drvFile = Join-Path $env:WINDIR "System32\drivers\ndisrd.sys"
            $drvVer = if (Test-Path $drvFile) { (Get-Item $drvFile).VersionInfo.FileVersion } else { "未安装" }

            $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
            $etwText = "UNVERIFIED (需管理员权限查询 ETW)"
            if ($isAdmin) {
                $null = & logman.exe query "ProxiFyreProcessTree" -ets 2>&1
                $etwText = if ($LASTEXITCODE -eq 0) { "Running" } else { "Not running" }
            }

            $inSession = ($env:XQ_WINTUN_ACTIVE -eq "1")
            $tunTag = "[" + (Get-XqTunPromptTag) + "]"
            $routeSuffix = if ($env:XQ_WINTUN_PORT) { ", Port=$($env:XQ_WINTUN_PORT)" } else { "" }
            $windowText = if (-not $inSession) {
                "OUTSIDE (当前窗口不在 TUN 会话内，显式代理由程序自行处理)"
            } elseif ($svc -and $svc.Status -eq "Running") {
                "ACTIVE (在 $tunTag 透明代理进程树内, RootPID=$($env:XQ_WINTUN_ROOT_PID)${routeSuffix})"
            } else {
                "OFF (在 $tunTag 进程树内, RootPID=$($env:XQ_WINTUN_ROOT_PID)${routeSuffix}，透明代理未运行，显式代理仍可能生效)"
            }
            $configStale = $false
            if ($cfgCheck.Valid -and $svc -and $svc.Status -eq "Running" -and $null -ne $cfgCheck.ConfigWriteUtc) {
                $configStale = Test-XqConfigStale -ConfigWriteUtc $cfgCheck.ConfigWriteUtc -ServiceStartUtc (Get-XqServiceStartUtc)
            }
            $routeSummary = "未配置"
            try {
                $rCfg = Get-XqRoutesConfig
                $syncedSlots = if ($cfgCheck.Valid) { [Math]::Max(0, $cfgCheck.RuleCount - 1) } else { 0 }
                $ctrl = Resolve-XqMihomoController -RoutesConfig $rCfg
                $ctrlState = if ($ctrl) {
                    try {
                        $null = Invoke-XqMihomoApi -Method GET -Path '/proxies' -TimeoutMs 1200 -Controller $ctrl
                        "Mihomo 已连接 ($($ctrl.Transport))"
                    } catch { "Mihomo 未响应" }
                } else { "未发现 Mihomo" }
                $routeSummary = "定义 $(@($rCfg.routes).Count) 个槽位 / PF 已同步 $syncedSlots 个 | $ctrlState（详见 xq_wintun route）"
            } catch {
                $routeSummary = "读取失败: $($_.Exception.Message)"
            }

            Write-Host "=== xq_wintun 状态检查 ===" -ForegroundColor Cyan
            Write-Host ("  NDISRD 驱动     : {0} (ndisrd.sys: {1})" -f $(if ($ndis) { "$($ndis.Status) [$($ndis.StartType)]" } else { "未注册" }), $drvVer)
            Write-Host ("  ProxiFyreService: {0}" -f $(if ($svc) { "$($svc.Status) [$($svc.StartType)]" } else { "未安装" }))
            Write-Host ("  右下角状态托盘  : {0}" -f $(if ($trayProc) { "Running (PID $($trayProc.Id))" } else { "未运行" }))
            Write-Host ("  ETW 进程树会话  : {0}" -f $etwText)
            Write-Host ("  启动壳          : {0} ({1})" -f $launcher, $(if (Test-Path $launcher) { "已就绪" } else { "缺失" }))
            if ($cfgCheck.Valid -and $configStale) {
                Write-Host ("  规则配置        : WARN ({0}, Rules={1}, Addr={2}, DNS={3}, Apps={4}) - 磁盘配置晚于服务启动时间，需重启服务重载" -f $cfgCheck.Endpoint, $cfgCheck.RuleCount, $cfgCheck.AddressFamilies, $cfgCheck.DnsMode, $cfgCheck.AppCount) -ForegroundColor Yellow
            } else {
                Write-Host ("  规则配置        : {0}" -f $(if ($cfgCheck.Valid) { "PASS ($($cfgCheck.Endpoint), Rules=$($cfgCheck.RuleCount), Addr=$($cfgCheck.AddressFamilies), DNS=$($cfgCheck.DnsMode), Apps=$($cfgCheck.AppCount))" } else { "FAIL - $($cfgCheck.Reason)" }))
            }
            Write-Host "  上游握手        : $handshake"
            Write-Host "  多路路由        : $routeSummary"
            Write-Host ("  当前窗口状态    : {0}" -f $windowText)
            if ($VerifyE2E) {
                $e2eText = ""
                $e2eColor = "Yellow"
                if (-not ($svc -and $svc.Status -eq "Running")) {
                    $e2eText = "SKIP (ProxiFyreService 未运行)"
                } elseif (-not $cfgCheck.Valid) {
                    $e2eText = "SKIP (配置校验未通过)"
                } elseif ($configStale) {
                    $e2eText = "SKIP (磁盘配置尚未重载，请重载服务后复测)"
                } else {
                    $e2eHost = $cfgCheck.Host
                    $e2ePort = [int]$cfgCheck.Port
                    $e2eLauncher = $launcher
                    $curSlotPort = Get-XqSessionSlotPort
                    if ($curSlotPort) {
                        $slotMatch = Find-XqSlotRule -ProxiFyreConfig $cfgCheck -Port $curSlotPort -BaseLauncherPath $launcher
                        if ($slotMatch.Rule -and (Test-Path -LiteralPath $slotMatch.LauncherPath -PathType Leaf)) {
                            $e2eHost = $slotMatch.Rule.Host
                            $e2ePort = $curSlotPort
                            $e2eLauncher = $slotMatch.LauncherPath
                        } else {
                            $e2eText = "FAIL (当前槽位 :$curSlotPort 规则或启动壳缺失，可能已退回直连)"
                            $e2eColor = "Red"
                        }
                    }
                    if (-not $e2eText) {
                        if (-not (Test-Path -LiteralPath $e2eLauncher -PathType Leaf)) {
                            $e2eText = "FAIL (启动壳缺失: $e2eLauncher)"
                            $e2eColor = "Red"
                        } else {
                            # 会话内必须沿用当前进程树。另起启动壳会掩盖服务重启后旧会话继承链断开的情况。
                            if ($inSession) { $e2eLauncher = $null }
                            $e2eRes = Test-XqEndToEndProtection -LauncherPath $e2eLauncher -ProxyHost $e2eHost -ProxyPort $e2ePort
                            $e2eText = $e2eRes.Summary
                            $e2eColor = if ($e2eRes.Passed) { "Green" } else { "Red" }
                        }
                    }
                }
                Write-Host ("  端到端保护自检  : {0}" -f $e2eText) -ForegroundColor $e2eColor
            }
            if ($pxf) {
                Write-Host ("  ProxifierDrv    : {0} [{1}]" -f $pxf.Status, $pxf.StartType) -ForegroundColor DarkGray
            }
        }

        { $_ -in "ui", "tray" } {
            if (-not (Test-Path -LiteralPath $trayExe)) {
                Write-Host "[X] 未找到托盘程序 $trayExe，请重新运行 install.ps1 编译。" -ForegroundColor Red
                return
            }
            if ($Action -eq "ui") {
                Start-XqTrayIfAvailable -OpenWindow
            } else {
                Start-XqTrayIfAvailable
            }
        }

        "on" {
            $svc = Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue
            if (-not $svc) {
                Write-Host "[X] ProxiFyreService 未安装，请先运行 install.ps1" -ForegroundColor Red
                return
            }
            $cfgCheck = Test-XqProxiFyreConfig -ConfigPath $cfgPath -LauncherPath $launcher
            if (-not $cfgCheck.Valid) {
                Write-Host "[X] 配置校验未通过，拒绝开启: $($cfgCheck.Reason)" -ForegroundColor Red
                return
            }
            $proxyHost = $cfgCheck.Host
            $proxyPort = $cfgCheck.Port
            $upCheck = Test-XqSocks5Upstream -ProxyHost $proxyHost -ProxyPort $proxyPort
            if (-not ($upCheck.Socks5Tcp -and $upCheck.UdpAssociate)) {
                Write-Host "[X] 上游 ${proxyHost}:${proxyPort} 不可用 ($($upCheck.Error))，拒绝开启" -ForegroundColor Red
                return
            }
            # 配置检查和上游探测需要时间，按此刻的服务状态判断是否需要启动。
            $svc.Refresh()
            $wasRunning = $svc.Status -eq "Running"
            if (-not $wasRunning) {
                try {
                    Invoke-XqServiceControl -Operation "Start"
                    $svc.Refresh()
                    $svc.WaitForStatus("Running", [TimeSpan]::FromSeconds(10))
                    Start-Sleep -Milliseconds 300
                } catch {
                    Write-Host "[X] 启动 ProxiFyreService 失败或超时: $($_.Exception.Message)" -ForegroundColor Red
                    return
                }
            }
            Start-XqTrayIfAvailable
            $trayProc = Get-XqSessionProcess -Name "xq-tun-tray" | Select-Object -First 1
            if ((Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue).Status -ne "Running") {
                Write-Host "[X] ProxiFyreService 未处于 Running 状态，请运行 xq_wintun status 检查。" -ForegroundColor Red
                return
            }
            $serviceText = if ($wasRunning) { "已在运行，本次未重载磁盘配置" } else { "已启动" }
            $trayText = if ($trayProc) { "托盘进程 PID $($trayProc.Id)" } else { "当前会话未检测到托盘进程" }
            Write-Host "[OK] ProxiFyreService $serviceText。$trayText。运行 xq_wintun shell 进入代理会话。" -ForegroundColor Green
            if ($wasRunning -and $null -ne $cfgCheck.ConfigWriteUtc -and
                (Test-XqConfigStale -ConfigWriteUtc $cfgCheck.ConfigWriteUtc -ServiceStartUtc (Get-XqServiceStartUtc))) {
                Write-Host "[!] 检测到 app-config.json 在服务启动后已修改，当前仍运行旧配置；如需应用新配置请通过托盘重载或先 off 再 on。" -ForegroundColor Yellow
            }
        }

        "off" {
            $svc = Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue
            if (-not $svc) {
                Write-Host "[!] ProxiFyreService 未安装" -ForegroundColor Yellow
                return
            }
            if ($svc.Status -eq "Stopped") {
                # 服务此前意外停止时也让因告警留驻的托盘收起退出。
                $null = Send-XqTrayStopNotice
            } else {
                try {
                    Invoke-XqServiceControl -Operation "Stop"
                    $svc.Refresh()
                    $svc.WaitForStatus("Stopped", [TimeSpan]::FromSeconds(10))
                } catch {
                    Write-Host "[X] 停止 ProxiFyreService 失败或超时: $($_.Exception.Message)" -ForegroundColor Red
                    return
                }
            }
            $svc.Refresh()
            if ($svc.Status -ne "Stopped") {
                Write-Host "[X] ProxiFyreService 未能停止 (当前: $($svc.Status))" -ForegroundColor Red
                return
            }
            if ($env:XQ_WINTUN_ACTIVE -eq "1") {
                Write-Host "[OK] ProxiFyreService 已停止，透明代理已关闭。新连接可能直连，显式代理仍可能生效。输入 exit 返回原窗口。" -ForegroundColor Yellow
            } else {
                Write-Host "[OK] ProxiFyreService 已停止 (右下角托盘将自动收起退出)" -ForegroundColor Yellow
            }
        }

        "shell" {
            $script:XqTrayShellCompleted = $false
            $svc = Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue
            if (-not $svc -or $svc.Status -ne "Running") {
                Write-Host "[X] ProxiFyreService 当前未运行，拒绝启动 (防止静默直连)。请先运行: xq_wintun on" -ForegroundColor Red
                return
            }
            $cfgCheck = Test-XqProxiFyreConfig -ConfigPath $cfgPath -LauncherPath $launcher
            if (-not $cfgCheck.Valid) {
                Write-Host "[X] 配置校验失败，拒绝启动: $($cfgCheck.Reason)" -ForegroundColor Red
                return
            }
            if ($null -ne $cfgCheck.ConfigWriteUtc -and
                (Test-XqConfigStale -ConfigWriteUtc $cfgCheck.ConfigWriteUtc -ServiceStartUtc (Get-XqServiceStartUtc))) {
                Write-Host "[X] 检测到 app-config.json 在服务启动后已修改，运行中的服务尚未重载最新配置（防止规则不符或静默直连）。请先通过托盘“刷新重加载配置”，或执行 xq_wintun off 后再 xq_wintun on。" -ForegroundColor Red
                return
            }
            $target = [pscustomobject]@{
                IsCustom      = $false
                Name          = ""
                Host          = $cfgCheck.Host
                Port          = [int]$cfgCheck.Port
                Endpoint      = $cfgCheck.Endpoint
                LauncherPath  = $launcher
                Group         = ""
                DefaultRegion = ""
                Mode          = "default"
            }
            $routesCfg = $null
            $effectiveRouteName = $RouteName
            # 未显式传 -Route / -Port / 地区开关且不在嵌套会话中时，若 routes.json 配置了 defaultRoute，自动切到该默认路由及其默认地区。
            if (-not $effectiveRouteName -and $RoutePort -le 0 -and -not $Region -and $env:XQ_WINTUN_ACTIVE -ne "1") {
                $rFile = Get-XqRoutesFilePath
                if ([IO.File]::Exists($rFile)) {
                    try {
                        $routesCfg = Get-XqRoutesConfig -RoutesPath $rFile
                        if ($routesCfg -and $routesCfg.defaultRoute) {
                            $effectiveRouteName = [string]$routesCfg.defaultRoute
                        }
                    } catch {
                        Write-Host "[X] $($_.Exception.Message)" -ForegroundColor Red
                        return
                    }
                }
            }
            if ($effectiveRouteName -or $RoutePort -gt 0) {
                try {
                    if ($null -eq $routesCfg) { $routesCfg = Get-XqRoutesConfig }
                    $target = Resolve-XqRouteTarget -RouteName $effectiveRouteName -RoutePort $RoutePort -RoutesConfig $routesCfg -ProxiFyreConfig $cfgCheck -BaseLauncherPath $launcher
                } catch {
                    Write-Host "[X] $($_.Exception.Message)" -ForegroundColor Red
                    return
                }
                if ($target.IsCustom -and -not (Test-Path -LiteralPath $target.LauncherPath -PathType Leaf)) {
                    Write-Host "[X] 路由槽位启动壳不存在: $($target.LauncherPath)。请执行: xq_wintun route sync-pf" -ForegroundColor Red
                    return
                }
            } else {
                # 嵌套在自定义槽位会话内且未显式指定新路由时，精确校验并探测当前槽位规则与启动壳；若已失效则 fail-closed 报错。
                $curSlotPort = Get-XqSessionSlotPort
                if ($curSlotPort) {
                    $slotMatch = Find-XqSlotRule -ProxiFyreConfig $cfgCheck -Port $curSlotPort -BaseLauncherPath $launcher
                    if (-not $slotMatch.Rule -or -not (Test-Path -LiteralPath $slotMatch.LauncherPath -PathType Leaf)) {
                        Write-Host "[X] 当前会话槽位 (:$curSlotPort) 规则或启动壳已失效（流量可能不再走该槽位），请执行 xq_wintun route sync-pf 或 exit 后重开会话。" -ForegroundColor Red
                        return
                    }
                    $target.Host = $slotMatch.Rule.Host
                    $target.Port = $curSlotPort
                    $target.Endpoint = $slotMatch.Rule.Endpoint
                    $target.LauncherPath = $slotMatch.LauncherPath
                    $target.Name = $env:XQ_WINTUN_ROUTE
                    $target.Mode = 'inherited'
                }
            }
            $effectiveRegion = if ($Region) { $Region } elseif ($NoRegion) { "" } elseif ($target.DefaultRegion) { $target.DefaultRegion } else { "" }

            $proxyHost = $target.Host
            $proxyPort = $target.Port
            $upCheck = Test-XqSocks5Upstream -ProxyHost $proxyHost -ProxyPort $proxyPort
            if (-not ($upCheck.Socks5Tcp -and $upCheck.UdpAssociate)) {
                Write-Host "[X] 上游 ${proxyHost}:${proxyPort} 握手失败 ($($upCheck.Error))，拒绝启动" -ForegroundColor Red
                return
            }
            try {
                $nodeLabel = Get-XqRouteNode -Target $target -RoutesConfig $routesCfg
            } catch {
                Write-Host "[X] $($_.Exception.Message)" -ForegroundColor Red
                return
            }
            if ($env:XQ_WINTUN_ACTIVE -eq "1") {
                if ((Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue).Status -ne "Running") {
                    Write-Host "[X] ProxiFyreService 当前未运行，拒绝启动 (防止静默直连)。请先运行: xq_wintun on" -ForegroundColor Red
                    return
                }
                $curTag = "[" + (Get-XqTunPromptTag) + "]"
                if ($RouteName -or $RoutePort -gt 0) {
                    $reRunHint = if ($RouteName) { "xq_wintun shell -Route $($target.Name)" } else { "xq_wintun shell -Port $($target.Port)" }
                    Write-Host "[!] 已在 $curTag 会话内，路由设置未改变。请先 exit 返回原窗口，再执行 $reRunHint。" -ForegroundColor Yellow
                } elseif ($Region) {
                    Write-Host "[!] 已在 $curTag 会话内，地区设置未改变。请先 exit 返回原窗口，再执行 xq_wintun shell -$Region。" -ForegroundColor Yellow
                } elseif ($NoRegion) {
                    Write-Host "[!] 已在 $curTag 会话内，-NoRegion 仅在启动时生效。请先 exit 返回原窗口，再执行 xq_wintun shell -NoRegion。" -ForegroundColor Yellow
                } elseif ($NoEnv) {
                    Write-Host "[!] 当前窗口已在 $curTag 会话内，-NoEnv 仅在启动时生效。请先 exit 返回原窗口，再执行 xq_wintun shell -NoEnv。" -ForegroundColor Yellow
                } else {
                    Write-Host "[OK] 当前窗口已在 $curTag 透明代理会话内 (RootPID=$($env:XQ_WINTUN_ROOT_PID))" -ForegroundColor Green
                }
                return
            }
            # 等待桌面启动托盘可能耗时数秒，在交给启动壳前复核服务状态。
            Start-XqTrayIfAvailable
            if ((Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue).Status -ne "Running") {
                Write-Host "[X] ProxiFyreService 尚未就绪，已取消启动终端。" -ForegroundColor Red
                return
            }
            Enter-XqWinTunSubShell -LauncherPath $target.LauncherPath -ProxyHost $proxyHost -ProxyPort $proxyPort -NoEnv $NoEnv -Region $effectiveRegion -RouteName $target.Name -NodeLabel $nodeLabel
        }

        { $_ -in "run", "start" } {
            $svc = Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue
            if (-not $svc -or $svc.Status -ne "Running") {
                Write-Host "[X] ProxiFyreService 当前未运行，拒绝启动 (防止静默直连)。请先运行: xq_wintun on" -ForegroundColor Red
                return
            }
            $cfgCheck = Test-XqProxiFyreConfig -ConfigPath $cfgPath -LauncherPath $launcher
            if (-not $cfgCheck.Valid) {
                Write-Host "[X] 配置校验失败，拒绝启动: $($cfgCheck.Reason)" -ForegroundColor Red
                return
            }
            if ($null -ne $cfgCheck.ConfigWriteUtc -and
                (Test-XqConfigStale -ConfigWriteUtc $cfgCheck.ConfigWriteUtc -ServiceStartUtc (Get-XqServiceStartUtc))) {
                Write-Host "[X] 检测到 app-config.json 在服务启动后已修改，运行中的服务尚未重载最新配置（防止规则不符或静默直连）。请先通过托盘“刷新重加载配置”，或执行 xq_wintun off 后再 xq_wintun on。" -ForegroundColor Red
                return
            }
            $target = [pscustomobject]@{
                IsCustom      = $false
                Name          = ""
                Host          = $cfgCheck.Host
                Port          = [int]$cfgCheck.Port
                Endpoint      = $cfgCheck.Endpoint
                LauncherPath  = $launcher
                Group         = ""
                DefaultRegion = ""
                Mode          = "default"
            }
            $explicitRouteSwitch = ($RouteName -or $RoutePort -gt 0)
            $routesCfg = $null
            if ($explicitRouteSwitch) {
                try {
                    $routesCfg = Get-XqRoutesConfig
                    $target = Resolve-XqRouteTarget -RouteName $RouteName -RoutePort $RoutePort -RoutesConfig $routesCfg -ProxiFyreConfig $cfgCheck -BaseLauncherPath $launcher
                } catch {
                    Write-Host "[X] $($_.Exception.Message)" -ForegroundColor Red
                    return
                }
                if ($target.IsCustom -and -not (Test-Path -LiteralPath $target.LauncherPath -PathType Leaf)) {
                    Write-Host "[X] 路由槽位启动壳不存在: $($target.LauncherPath)。请执行: xq_wintun route sync-pf" -ForegroundColor Red
                    return
                }
            } else {
                # 在槽位会话内执行不带 -Route/-Port 的 run/start 时，必须沿用当前槽位启动壳与规则，绝不悄悄切回主出口 (如 3066) 或误配非槽位规则。
                $curSlotPort = Get-XqSessionSlotPort
                if ($curSlotPort) {
                    $slotMatch = Find-XqSlotRule -ProxiFyreConfig $cfgCheck -Port $curSlotPort -BaseLauncherPath $launcher
                    if (-not $slotMatch.Rule) {
                        Write-Host "[X] 当前会话槽位 (:$curSlotPort) 未同步至 app-config.json（缺少绑定 $($slotMatch.LauncherPath) 的规则），拒绝回落主出口 ($($cfgCheck.Endpoint))；请执行 xq_wintun route sync-pf 或 exit 后重开会话。" -ForegroundColor Red
                        return
                    }
                    if (-not (Test-Path -LiteralPath $slotMatch.LauncherPath -PathType Leaf)) {
                        Write-Host "[X] 当前会话槽位启动壳不存在: $($slotMatch.LauncherPath)，拒绝回落主出口 ($($cfgCheck.Endpoint))；请执行 xq_wintun route sync-pf。" -ForegroundColor Red
                        return
                    }
                    $target = [pscustomobject]@{
                        IsCustom      = $true
                        Name          = $env:XQ_WINTUN_ROUTE
                        Host          = $slotMatch.Rule.Host
                        Port          = $curSlotPort
                        Endpoint      = $slotMatch.Rule.Endpoint
                        LauncherPath  = $slotMatch.LauncherPath
                        Group         = ""
                        DefaultRegion = ""
                        Mode          = "inherited"
                    }
                }
            }
            if ($explicitRouteSwitch -and $target.IsCustom -and $env:XQ_WINTUN_ACTIVE -eq "1") {
                $curTag = "[" + (Get-XqTunPromptTag) + "]"
                Write-Host "[X] 当前已在 $curTag 代理会话内，不支持嵌套切换 -Route/-Port（以保持环境变量、提示符与进程树一致）；请先 exit 返回普通终端再执行。" -ForegroundColor Red
                return
            }
            $proxyHost = $target.Host
            $proxyPort = $target.Port
            $upCheck = Test-XqSocks5Upstream -ProxyHost $proxyHost -ProxyPort $proxyPort
            if (-not ($upCheck.Socks5Tcp -and $upCheck.UdpAssociate)) {
                Write-Host "[X] 上游 ${proxyHost}:${proxyPort} 握手失败 ($($upCheck.Error))，拒绝启动" -ForegroundColor Red
                return
            }
            try {
                $null = Get-XqRouteNode -Target $target -RoutesConfig $routesCfg
            } catch {
                Write-Host "[X] $($_.Exception.Message)" -ForegroundColor Red
                return
            }
            if (-not $CommandArgs -or $CommandArgs.Count -eq 0) {
                Write-Host "[X] 用法: xq_wintun $Action [-Route <别名> | -Port <端口>] [-NoEnv] <程序或命令> [参数...]" -ForegroundColor Red
                return
            }

            try {
                $CommandArgs[0] = Resolve-XqWinTunApplication $CommandArgs[0]
            } catch {
                Write-Host "[X] $($_.Exception.Message)" -ForegroundColor Red
                return
            }
            if ([IO.Path]::GetExtension($CommandArgs[0]) -in '.cmd', '.bat') {
                foreach ($argument in $CommandArgs) {
                    if ($argument -match '["\r\n\x00]') {
                        throw "批处理参数不能包含双引号、换行或空字符，请直接运行目标 exe。"
                    }
                }
            }

            Start-XqTrayIfAvailable
            if ((Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue).Status -ne "Running") {
                Write-Host "[X] ProxiFyreService 尚未就绪，已取消启动程序。" -ForegroundColor Red
                return
            }

            $runOverrides = @{}
            if ($target.IsCustom) {
                $runOverrides["XQ_WINTUN_ROUTE"] = $target.Name
                $runOverrides["XQ_WINTUN_PORT"]  = [string]$proxyPort
            }
            $chosenLauncher = $target.LauncherPath
            Invoke-XqWinTunProcess -NoEnv $NoEnv -Overrides $runOverrides -Command {
                if ($Action -eq "run") {
                    # 旧式参数传递会丢掉空字符串，也不会转义带空格路径末尾的反斜杠。
                    if ($PSNativeCommandArgumentPassing -eq 'Legacy') {
                        $CommandArgs = @($CommandArgs | ForEach-Object { Format-XqWin32Arg $_ })
                    }
                    $global:LASTEXITCODE = 126
                    & $chosenLauncher "--" @CommandArgs
                } else {
                    $formattedArgs = (@("--") + $CommandArgs | ForEach-Object { Format-XqWin32Arg $_ }) -join " "
                    try {
                        $bgProc = Start-Process -FilePath $chosenLauncher -ArgumentList $formattedArgs -WindowStyle Hidden -PassThru -ErrorAction Stop
                    } catch {
                        Write-Host "[X] 后台启动壳启动失败: $($_.Exception.Message)" -ForegroundColor Red
                        return
                    }
                    $routeTag = if ($target.IsCustom) { " [Route=$($target.Name):$proxyPort]" } else { "" }
                    Write-Host ("[i] 已创建后台启动壳{0} (RootPID={1})，尚未确认目标程序是否启动: {2}" -f $routeTag, $bgProc.Id, $CommandArgs[0]) -ForegroundColor Cyan
                }
            }
        }
    }
}

Register-ArgumentCompleter -CommandName 'xq_wintun' -Native:$false -ScriptBlock {
    param([string]$wordToComplete = '', $commandAst, $cursorPosition)
    # 补全由 PowerShell 单独调用，关闭继承的严格模式以容许路由字段缺省。
    Set-StrictMode -Off
    $elements = @($commandAst.CommandElements)
    $tokens = @()
    for ($i = 1; $i -lt $elements.Count; $i++) {
        $el = $elements[$i]
        if ($cursorPosition -ge $el.Extent.StartOffset -and $cursorPosition -le $el.Extent.EndOffset) { continue }
        if ($el.Extent.StartOffset -ge $cursorPosition) { continue }
        $val = if ($el -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
            $el.Value
        } else {
            $el.Extent.Text.Trim('"', "'", [char]0x2018, [char]0x2019, [char]0x201A, [char]0x201B)
        }
        $tokens += $val
    }

    $quote = ''
    $cleanWord = $wordToComplete
    if ($cleanWord.Length -gt 0 -and $cleanWord[0] -in @("'", '"', [char]0x2018, [char]0x2019)) {
        $quote = if ($cleanWord[0] -eq '"') { '"' } else { "'" }
        $cleanWord = $cleanWord.Substring(1)
        if ($cleanWord.EndsWith($quote, [System.StringComparison]::Ordinal)) {
            $cleanWord = $cleanWord.Substring(0, $cleanWord.Length - 1)
        }
    }

    # 自包含读取路由别名与端口，避免跨脚本作用域调用 Get-XqRoutesConfig 时解析失败。
    $routeNames = @('us', 'sg', 'jp', 'hk', 'de', 'uk', 'kr', 'v2rayn')
    $routePorts = @('17001', '17002', '17003', '17004', '17005', '17006', '17007', '16880')
    try {
        $rPath = if (-not [string]::IsNullOrWhiteSpace($env:XQ_WINTUN_ROUTES_FILE)) {
            $env:XQ_WINTUN_ROUTES_FILE
        } else {
            Join-Path $env:LOCALAPPDATA 'xq-wintun\routes.json'
        }
        if ([IO.File]::Exists($rPath)) {
            $rParsed = ConvertFrom-Json -InputObject ([IO.File]::ReadAllText($rPath, [Text.Encoding]::UTF8)) -ErrorAction Stop
            if ($rParsed -and $rParsed.routes) {
                $loadedNames = @($rParsed.routes | Where-Object { $_.name } | ForEach-Object { [string]$_.name })
                $loadedPorts = @($rParsed.routes | Where-Object { $_.port } | ForEach-Object { [string]$_.port })
                if ($loadedNames.Count -gt 0) { $routeNames = $loadedNames }
                if ($loadedPorts.Count -gt 0) { $routePorts = $loadedPorts }
            }
        }
    } catch { }

    $candidates = @()
    if ($tokens.Count -eq 0) {
        $candidates = @('status', 'on', 'off', 'ui', 'tray', 'route', 'shell', 'run', 'start')
    } else {
        $sub = $tokens[0].ToLowerInvariant()
        $rest = @(if ($tokens.Count -gt 1) { $tokens[1..($tokens.Count - 1)] })
        $prevTok = if ($rest.Count -gt 0) { [string]$rest[-1] } else { '' }
        switch ($sub) {
            'status' {
                if ($rest.Count -eq 0) {
                    $candidates = @('-Verify')
                }
            }
            'route' {
                if ($rest.Count -eq 0) {
                    $candidates = @('list', 'nodes', 'set', 'ping', 'verify', 'alias', 'default', 'refresh', 'sync-pf')
                } else {
                    $rAct = $rest[0].ToLowerInvariant()
                    if ($rest.Count -eq 1 -and $rAct -in @('set', 'alias')) {
                        $candidates = $routeNames
                    } elseif ($rest.Count -eq 1 -and $rAct -eq 'ping') {
                        $candidates = @('all') + $routeNames
                    } elseif ($rAct -eq 'verify') {
                        $candidates = @('main') + $routeNames + $routePorts
                        if ($rest -notcontains '-Json') { $candidates += '-Json' }
                    } elseif ($rest.Count -eq 1 -and $rAct -eq 'default') {
                        $candidates = $routeNames + @('none')
                    } elseif ($rAct -eq 'alias' -and $prevTok -ieq '-Region') {
                        $candidates = @('US', 'SG', 'JP', 'HK', 'DE', 'UK', 'KR', 'none')
                    } elseif ($rAct -eq 'alias' -and $rest.Count -ge 3) {
                        if (-not ($rest | Where-Object { $_ -ieq '-Region' })) { $candidates = @('-Region') }
                    }
                }
            }
            'shell' {
                if ($prevTok -ieq '-Route') {
                    $candidates = $routeNames
                } elseif ($prevTok -ieq '-Port') {
                    $candidates = $routePorts
                } else {
                    $regionFlags = @('-US', '-SG', '-JP', '-HK', '-DE', '-UK', '-KR')
                    $hasRegion   = [bool]($rest | Where-Object { $t = $_; ($t -ieq '-NoRegion') -or ($regionFlags | Where-Object { $_ -ieq $t }) })
                    $hasNoEnv    = [bool]($rest | Where-Object { $_ -ieq '-NoEnv' })
                    $hasRouteSel = [bool]($rest | Where-Object { $_ -ieq '-Route' -or $_ -ieq '-Port' })
                    if (-not $hasRouteSel) { $candidates += '-Route', '-Port' }
                    if (-not $hasRegion)   { $candidates += $regionFlags + @('-NoRegion') }
                    if (-not $hasNoEnv)    { $candidates += '-NoEnv' }
                }
            }
            { $_ -in 'run', 'start' } {
                $afterTarget = $false
                $hasNoEnv = $false
                $hasRouteSel = $false
                $expectingValueFor = ''
                for ($k = 0; $k -lt $rest.Count; $k++) {
                    $t = $rest[$k]
                    if ($expectingValueFor) {
                        $expectingValueFor = ''
                        continue
                    }
                    if ($t -eq '--') { $afterTarget = $true; break }
                    if ($t -ieq '-NoEnv') { $hasNoEnv = $true; continue }
                    if ($t -ieq '-Route' -or $t -ieq '-Port') {
                        $hasRouteSel = $true
                        $expectingValueFor = $t
                        continue
                    }
                    $afterTarget = $true
                    break
                }
                if (-not $afterTarget) {
                    if ($expectingValueFor -ieq '-Route') {
                        $candidates = $routeNames
                    } elseif ($expectingValueFor -ieq '-Port') {
                        $candidates = $routePorts
                    } elseif ($cleanWord.StartsWith('-', [System.StringComparison]::Ordinal)) {
                        # 仅在用户输入 '-' 前缀时补全选项，空词时留给 PowerShell 原生文件路径/命令补全回退
                        if (-not $hasRouteSel) { $candidates += '-Route', '-Port' }
                        if (-not $hasNoEnv) { $candidates += '-NoEnv' }
                        $candidates += '--'
                    }
                }
            }
        }
    }

    foreach ($item in $candidates) {
        if ($item.StartsWith($cleanWord, [System.StringComparison]::OrdinalIgnoreCase)) {
            $completionText = if ($quote) { "${quote}${item}${quote}" } else { $item }
            [System.Management.Automation.CompletionResult]::new($completionText, $item, 'ParameterValue', $item)
        }
    }
}
