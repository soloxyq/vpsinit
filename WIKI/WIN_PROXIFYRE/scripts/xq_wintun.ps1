#requires -Version 7.3
# xq_wintun-tray-api: 1
# (上一行供托盘确认脚本支持 shell -US/-SG；托盘与本脚本的调用约定变化时同步修改两处)
# ProxiFyre 单终端进程树透明代理控制函数 (Windows 11 原生，PowerShell 7.3+)
# 用法:
#   xq_wintun on                             # 开启后台 ProxiFyreService 与右下角托盘 (不自动进入子会话)
#   xq_wintun off                            # 停止后台 ProxiFyreService (不自动退出当前窗口)
#   xq_wintun status                         # 免提权查看驱动、服务、托盘、配置、上游握手及当前窗口状态
#   xq_wintun ui                             # 打开右下角托盘配置界面 (代理出口 + app-config.json 热重载)
#   xq_wintun shell [-US|-SG] [-NoEnv]       # 进入 [TUN] 会话，可选洛杉矶英文或新加坡中文；输入 exit 返回原窗口
#   xq_wintun run   [-NoEnv] <cmd> [args...] # 前台运行单条命令并等待结束
#   xq_wintun start [-NoEnv] <exe> [args...] # 后台启动 GUI/IDE 进透明代理树，终端立即返回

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
        [string]$ConfigPath = "C:\Program Files\ProxiFyre\app-config.json",
        [string]$LauncherPath = (Join-Path $env:LOCALAPPDATA "xq-wintun\xq-tun-run.exe"),
        [switch]$BeforeInstall
    )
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
    if (-not $cfg.PSObject.Properties['proxies'] -or $cfg.PSObject.Properties['proxies'].Name -cne 'proxies' -or ($cfg.proxies -isnot [System.Array]) -or ($cfg.proxies.Count -ne 1)) {
        $cnt = if ($cfg.proxies -is [System.Array]) { $cfg.proxies.Count } else { 0 }
        return [pscustomobject]@{ Valid = $false; Reason = "xq_wintun 仅支持单条代理规则 (proxies 必须为长度 1 的数组，当前: $cnt)" }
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
    $rule = $cfg.proxies[0]
    if ($null -eq $rule -or $rule -isnot [pscustomobject]) {
        return [pscustomobject]@{ Valid = $false; Reason = "proxies[0] 不是有效的规则对象" }
    }
    # PowerShell 的属性查找忽略大小写，必须核对 JSON 中实际使用的字段名。
    foreach ($name in 'enabled', 'includeChildren', 'socks5ProxyEndpoint', 'appNames', 'supportedProtocols', 'supportedAddressFamilies') {
        $property = $rule.PSObject.Properties[$name]
        if ($property -and $property.Name -cne $name) {
            return [pscustomobject]@{ Valid = $false; Reason = "字段名大小写不正确，应为 $name" }
        }
    }
    if ($rule.PSObject.Properties['enabled'] -and $null -ne $rule.enabled) {
        if (($rule.enabled -isnot [bool]) -or (-not $rule.enabled)) {
            return [pscustomobject]@{ Valid = $false; Reason = "enabled 必须缺省、为 null 或布尔值 true" }
        }
    }
    if (-not $rule.PSObject.Properties['includeChildren'] -or ($rule.includeChildren -isnot [bool]) -or (-not $rule.includeChildren)) {
        return [pscustomobject]@{ Valid = $false; Reason = "includeChildren 必须为布尔值 true" }
    }
    if (-not $rule.PSObject.Properties['socks5ProxyEndpoint'] -or ($rule.socks5ProxyEndpoint -isnot [string])) {
        return [pscustomobject]@{ Valid = $false; Reason = "socks5ProxyEndpoint 必须为字符串" }
    }
    $epMatch = [regex]::Match($rule.socks5ProxyEndpoint, '\A([^:\s]+):([0-9]+)\z')
    $epPort = 0
    if (-not $epMatch.Success -or -not [int]::TryParse($epMatch.Groups[2].Value, [ref]$epPort) -or $epPort -lt 1 -or $epPort -gt 65535) {
        return [pscustomobject]@{ Valid = $false; Reason = "socks5ProxyEndpoint 格式无效: $($rule.socks5ProxyEndpoint)" }
    }
    $epHost = $epMatch.Groups[1].Value
    $hostType = [Uri]::CheckHostName($epHost)
    $validHost = if ($epHost -match '\A[0-9.]+\z') {
        $hostType -eq [UriHostNameType]::IPv4 -and $epHost.Split('.').Length -eq 4
    } else {
        $hostType -eq [UriHostNameType]::Dns
    }
    if (-not $validHost) {
        return [pscustomobject]@{ Valid = $false; Reason = "代理地址必须为有效的 IPv4 地址或主机名" }
    }

    if (-not $rule.PSObject.Properties['appNames'] -or ($rule.appNames -isnot [System.Array]) -or ($rule.appNames.Count -eq 0)) {
        return [pscustomobject]@{ Valid = $false; Reason = "appNames 必须为非空字符串数组" }
    }
    $hasLauncher = $false
    foreach ($item in $rule.appNames) {
        if (($item -isnot [string]) -or [string]::IsNullOrWhiteSpace($item)) {
            return [pscustomobject]@{ Valid = $false; Reason = "appNames 包含非字符串或空白项" }
        }
        if ([string]::Equals($item, $LauncherPath, [System.StringComparison]::OrdinalIgnoreCase)) {
            $hasLauncher = $true
        }
    }
    if (-not $hasLauncher) {
        return [pscustomobject]@{ Valid = $false; Reason = "appNames 中必须包含启动壳 $LauncherPath" }
    }

    if ($rule.PSObject.Properties['supportedProtocols']) {
        if ($rule.supportedProtocols -isnot [System.Array]) {
            return [pscustomobject]@{ Valid = $false; Reason = "supportedProtocols 必须为字符串数组" }
        }
        $hasTcp = $false; $hasUdp = $false
        foreach ($pv in $rule.supportedProtocols) {
            if ($pv -isnot [string]) {
                return [pscustomobject]@{ Valid = $false; Reason = "supportedProtocols 包含非字符串元素" }
            }
            if ([string]::Equals($pv, "TCP", [System.StringComparison]::OrdinalIgnoreCase)) { $hasTcp = $true }
            if ([string]::Equals($pv, "UDP", [System.StringComparison]::OrdinalIgnoreCase)) { $hasUdp = $true }
        }
        if (-not ($hasTcp -and $hasUdp)) {
            return [pscustomobject]@{ Valid = $false; Reason = "supportedProtocols 必须同时包含 TCP 与 UDP" }
        }
    }

    if (-not $rule.PSObject.Properties['supportedAddressFamilies'] -or ($rule.supportedAddressFamilies -isnot [System.Array]) -or ($rule.supportedAddressFamilies.Count -ne 1) -or ($rule.supportedAddressFamilies[0] -isnot [string]) -or (-not [string]::Equals($rule.supportedAddressFamilies[0], "IPv4", [System.StringComparison]::OrdinalIgnoreCase))) {
        return [pscustomobject]@{ Valid = $false; Reason = 'supportedAddressFamilies 必须固定为 ["IPv4"] 以防 IPv6 泄漏' }
    }

    $writeUtc = try {
        if ([System.IO.File]::Exists($ConfigPath)) { [System.IO.File]::GetLastWriteTimeUtc($ConfigPath) } else { $null }
    } catch { $null }

    return [pscustomobject]@{
        Valid           = $true
        Reason          = "OK"
        Host            = $epHost
        Port            = $epPort
        Endpoint        = "${epHost}:${epPort}"
        AddressFamilies = ($rule.supportedAddressFamilies -join ",")
        DnsMode         = $(if ($cfg.PSObject.Properties['dns'] -and $cfg.dns -and $cfg.dns.PSObject.Properties['mode'] -and $cfg.dns.mode) { $cfg.dns.mode } else { "Direct" })
        AppCount        = $rule.appNames.Count
        ConfigWriteUtc  = $writeUtc
    }
}

# ProxiFyre.exe 运行在 Session 0 (LocalSystem)，普通用户调 OpenProcess/Process.StartTime 会被拒绝；
# 经 CIM 查询 Win32_Service.ProcessId 与 Win32_Process.CreationDate 可免提权读取服务启动时刻。
function Get-XqServiceStartUtc {
    param([string]$ServiceName = "ProxiFyreService")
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

function Invoke-XqServiceControl {
    param([ValidateSet("Start", "Stop")][string]$Operation)
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    $cmd = if ($Operation -eq "Start") { "Start-Service -Name 'ProxiFyreService'" } else { "Stop-Service -Name 'ProxiFyreService' -Force" }
    if ($isAdmin) {
        Invoke-Expression $cmd
    } else {
        $p = Start-Process -FilePath "powershell.exe" -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ArgumentList "-NoProfile", "-Command", $cmd
        if ($p.ExitCode -ne 0) {
            throw "提权执行 $Operation ProxiFyreService 失败 (exit code $($p.ExitCode))"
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

function Enter-XqWinTunSubShell {
    param(
        [string]$LauncherPath,
        [string]$ProxyHost,
        [int]$ProxyPort,
        [bool]$NoEnv,
        [ValidateSet("", "US", "SG")][string]$Region = ""
    )
    $currentShell = Join-Path $PSHOME "pwsh.exe"
    $shellArgs = @("-NoLogo")
    $tunLabel = if ($Region) { "[TUN:$Region]" } else { "[TUN]" }
    $regionBanner = ""

    $overrides = @{}
    $savedTitle = $null
    try { $savedTitle = $Host.UI.RawUI.WindowTitle } catch { }

    try {
        if ($Region) {
            if ($Region -eq "US") {
                $zone = "Pacific Standard Time"
                $tzVal = "PST8PDT"
                $culture = "en-US"
            } else {
                $zone = "Singapore Standard Time"
                # Windows Python 和 Git 会误读 Asia/Singapore；本机已用新加坡时区时直接用系统值。
                $tzVal = if ([TimeZoneInfo]::Local.Id -ne $zone) { "Asia/Singapore" } else { $null }
                $culture = "zh-SG"
            }
            $posixLocale = $culture.Replace("-", "_") + ".UTF-8"
            $overrides = @{
                TZ = $tzVal
                LANG = $posixLocale
                LC_ALL = $posixLocale
                LC_CTYPE = $posixLocale
                XQ_WINTUN_REGION = $Region
            }
            $shellArgs += "-NoExit", "-Command", "[Globalization.CultureInfo]::CurrentCulture=[Globalization.CultureInfo]::CurrentUICulture=[Globalization.CultureInfo]::GetCultureInfo('$culture')"
            $now = [TimeZoneInfo]::ConvertTimeBySystemTimeZoneId([DateTimeOffset]::Now, $zone)
            $regionBanner = " | $zone | $culture | $($now.ToString('yyyy-MM-dd HH:mm:ss zzz'))"
        }
        try {
            if ($savedTitle -and $savedTitle -notmatch '^\[TUN(?:[:\-][^\]]+)?\]') {
                $Host.UI.RawUI.WindowTitle = "$tunLabel $savedTitle"
            }
        } catch { }

        Write-Host "[OK] 正在启动 $tunLabel 透明代理会话 -> ${ProxyHost}:${ProxyPort}${regionBanner} (输入 exit 返回原窗口)" -ForegroundColor Green
        Invoke-XqWinTunProcess -NoEnv $NoEnv -Overrides $overrides -Command {
            & $LauncherPath "--" $currentShell @shellArgs
        }
        Write-Host "[OK] $tunLabel 子会话已结束，已返回原窗口。" -ForegroundColor DarkGray
    } finally {
        try { if ($null -ne $savedTitle) { $Host.UI.RawUI.WindowTitle = $savedTitle } } catch { }
    }
}

# 当处于 xq-tun-run 透明代理子进程树内时：按会话地区同步语言区域，并无损为提示符加上青色 [TUN]/[TUN:US]/[TUN:SG] 前缀；服务未运行时改为红色 [-OFF]
if ($env:XQ_WINTUN_ACTIVE -eq "1") {
    if ($env:XQ_WINTUN_REGION -in "US", "SG") {
        $xqCulture = if ($env:XQ_WINTUN_REGION -eq "US") { "en-US" } else { "zh-SG" }
        [Globalization.CultureInfo]::CurrentCulture = [Globalization.CultureInfo]::GetCultureInfo($xqCulture)
        [Globalization.CultureInfo]::CurrentUICulture = [Globalization.CultureInfo]::CurrentCulture
        Remove-Variable -Name xqCulture -ErrorAction SilentlyContinue
    }
    $promptCmd = Get-Command -Name "prompt" -CommandType Function -ErrorAction SilentlyContinue
    if ($promptCmd -and $promptCmd.ScriptBlock -and $promptCmd.Definition -notmatch 'XqWinTunOrigPromptSb') {
        $global:XqWinTunOrigPromptSb = $promptCmd.ScriptBlock
        function global:prompt {
            $lastOk = $?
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
            $tag = if ($env:XQ_WINTUN_REGION) { "TUN:$($env:XQ_WINTUN_REGION)" } else { "TUN" }
            $svc = Get-Service -Name "ProxiFyreService" -ErrorAction Ignore
            if ($svc -and $svc.Status -eq "Running") {
                return "${esc}[96m[${tag}]${esc}[0m $rendered"
            }
            return "${esc}[91m[${tag}-OFF]${esc}[0m $rendered"
        }
    }
}

function xq_wintun {
    # 原生 $args 解析，确保 xq_wintun run/start 后的子命令 -flag 不被 PowerShell 误拦截
    $Action = if ($args.Count -ge 1) { ([string]$args[0]).ToLowerInvariant() } else { "status" }
    if ($Action -notin @("status", "on", "off", "ui", "tray", "shell", "run", "start")) {
        Write-Host "[X] 未知子命令 '$Action'。可用: on | off | status | ui | shell | run | start" -ForegroundColor Red
        return
    }

    $NoEnv = $false
    $Region = ""
    $CommandArgs = @()

    if ($Action -in @("run", "start")) {
        $idx = 1
        while ($idx -lt $args.Count) {
            $tok = [string]$args[$idx]
            if ($tok -ieq "-NoEnv") {
                $NoEnv = $true
                $idx++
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
            } elseif ($tok -ieq "-US" -or $tok -ieq "-SG") {
                if ($Region) {
                    Write-Host "[X] -US 与 -SG 互斥，一次只能指定一个地区。" -ForegroundColor Red
                    return
                }
                $Region = $tok.Substring(1).ToUpperInvariant()
            } else {
                Write-Host "[X] 用法: xq_wintun shell [-US | -SG] [-NoEnv]" -ForegroundColor Red
                return
            }
        }
    } elseif ($args.Count -gt 1) {
        Write-Host "[X] 用法: xq_wintun $Action (该子命令不接受额外参数；进入透明代理会话请用 xq_wintun shell)" -ForegroundColor Red
        return
    }

    $launcher = Join-Path $env:LOCALAPPDATA "xq-wintun\xq-tun-run.exe"
    $trayExe  = Join-Path $env:LOCALAPPDATA "xq-wintun\xq-tun-tray.exe"
    $cfgPath  = "C:\Program Files\ProxiFyre\app-config.json"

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
            $tunTag = if ($env:XQ_WINTUN_REGION) { "[TUN:$($env:XQ_WINTUN_REGION)]" } else { "[TUN]" }
            $windowText = if (-not $inSession) {
                "OUTSIDE (当前窗口不在 TUN 会话内，显式代理由程序自行处理)"
            } elseif ($svc -and $svc.Status -eq "Running") {
                "ACTIVE (在 $tunTag 透明代理进程树内, RootPID=$($env:XQ_WINTUN_ROOT_PID))"
            } else {
                "OFF (在 $tunTag 进程树内, RootPID=$($env:XQ_WINTUN_ROOT_PID)，透明代理未运行，显式代理仍可能生效)"
            }
            $configStale = $false
            if ($cfgCheck.Valid -and $svc -and $svc.Status -eq "Running" -and $null -ne $cfgCheck.ConfigWriteUtc) {
                $configStale = Test-XqConfigStale -ConfigWriteUtc $cfgCheck.ConfigWriteUtc -ServiceStartUtc (Get-XqServiceStartUtc)
            }
            Write-Host "=== xq_wintun 状态检查 ===" -ForegroundColor Cyan
            Write-Host ("  NDISRD 驱动     : {0} (ndisrd.sys: {1})" -f $(if ($ndis) { "$($ndis.Status) [$($ndis.StartType)]" } else { "未注册" }), $drvVer)
            Write-Host ("  ProxiFyreService: {0}" -f $(if ($svc) { "$($svc.Status) [$($svc.StartType)]" } else { "未安装" }))
            Write-Host ("  右下角状态托盘  : {0}" -f $(if ($trayProc) { "Running (PID $($trayProc.Id))" } else { "未运行" }))
            Write-Host ("  ETW 进程树会话  : {0}" -f $etwText)
            Write-Host ("  启动壳          : {0} ({1})" -f $launcher, $(if (Test-Path $launcher) { "已就绪" } else { "缺失" }))
            if ($cfgCheck.Valid -and $configStale) {
                Write-Host ("  规则配置        : WARN ({0}, Addr={1}, DNS={2}, Apps={3}) - 磁盘配置晚于服务启动时间，需重启服务重载" -f $cfgCheck.Endpoint, $cfgCheck.AddressFamilies, $cfgCheck.DnsMode, $cfgCheck.AppCount) -ForegroundColor Yellow
            } else {
                Write-Host ("  规则配置        : {0}" -f $(if ($cfgCheck.Valid) { "PASS ($($cfgCheck.Endpoint), Addr=$($cfgCheck.AddressFamilies), DNS=$($cfgCheck.DnsMode), Apps=$($cfgCheck.AppCount))" } else { "FAIL - $($cfgCheck.Reason)" }))
            }
            Write-Host "  上游握手        : $handshake"
            Write-Host ("  当前窗口状态    : {0}" -f $windowText)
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
            # 即使服务此前已意外停止，也发一次通知让因告警留驻的托盘立即收起退出。
            $null = Send-XqTrayStopNotice
            if ($svc.Status -ne "Stopped") {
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
            $proxyHost = $cfgCheck.Host
            $proxyPort = $cfgCheck.Port
            $upCheck = Test-XqSocks5Upstream -ProxyHost $proxyHost -ProxyPort $proxyPort
            if (-not ($upCheck.Socks5Tcp -and $upCheck.UdpAssociate)) {
                Write-Host "[X] 上游 ${proxyHost}:${proxyPort} 握手失败 ($($upCheck.Error))，拒绝启动" -ForegroundColor Red
                return
            }
            if ($env:XQ_WINTUN_ACTIVE -eq "1") {
                if ((Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue).Status -ne "Running") {
                    Write-Host "[X] ProxiFyreService 当前未运行，拒绝启动 (防止静默直连)。请先运行: xq_wintun on" -ForegroundColor Red
                    return
                }
                $curTag = if ($env:XQ_WINTUN_REGION) { "[TUN:$($env:XQ_WINTUN_REGION)]" } else { "[TUN]" }
                if ($Region) {
                    Write-Host "[!] 已在 $curTag 会话内，地区设置未改变。请先 exit 返回原窗口，再执行 xq_wintun shell -$Region。" -ForegroundColor Yellow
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
            Enter-XqWinTunSubShell -LauncherPath $launcher -ProxyHost $proxyHost -ProxyPort $proxyPort -NoEnv $NoEnv -Region $Region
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
            $proxyHost = $cfgCheck.Host
            $proxyPort = $cfgCheck.Port
            $upCheck = Test-XqSocks5Upstream -ProxyHost $proxyHost -ProxyPort $proxyPort
            if (-not ($upCheck.Socks5Tcp -and $upCheck.UdpAssociate)) {
                Write-Host "[X] 上游 ${proxyHost}:${proxyPort} 握手失败 ($($upCheck.Error))，拒绝启动" -ForegroundColor Red
                return
            }
            if (-not $CommandArgs -or $CommandArgs.Count -eq 0) {
                Write-Host "[X] 用法: xq_wintun $Action [-NoEnv] <程序或命令> [参数...]" -ForegroundColor Red
                return
            }

            # 启动壳经 CreateProcess 拉起子进程，裸命令名只会自动补 .exe；npm 等安装的 .cmd/.bat 垫片需先解析为完整路径
            $app = Get-Command -Name ([WildcardPattern]::Escape($CommandArgs[0])) -CommandType Application -All -ErrorAction SilentlyContinue |
                Where-Object { $_.Extension -in ".exe", ".com", ".cmd", ".bat" } | Select-Object -First 1
            if ($app -and $app.Extension -in ".cmd", ".bat") {
                $CommandArgs[0] = $app.Path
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

            Invoke-XqWinTunProcess -NoEnv $NoEnv -Command {
                if ($Action -eq "run") {
                    # 旧式参数传递会丢掉空字符串，也不会转义带空格路径末尾的反斜杠。
                    if ($PSNativeCommandArgumentPassing -eq 'Legacy') {
                        $CommandArgs = @($CommandArgs | ForEach-Object { Format-XqWin32Arg $_ })
                    }
                    & $launcher "--" @CommandArgs
                } else {
                    $formattedArgs = (@("--") + $CommandArgs | ForEach-Object { Format-XqWin32Arg $_ }) -join " "
                    $bgProc = Start-Process -FilePath $launcher -ArgumentList $formattedArgs -WindowStyle Hidden -PassThru
                    Write-Host ("[OK] 已在透明代理进程树后台启动 (RootPID={0}) -> {1}" -f $bgProc.Id, ($CommandArgs -join " ")) -ForegroundColor Green
                }
            }
        }
    }
}

Register-ArgumentCompleter -CommandName 'xq_wintun' -Native:$false -ScriptBlock {
    param([string]$wordToComplete = '', $commandAst, $cursorPosition)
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

    $candidates = @()
    if ($tokens.Count -eq 0) {
        $candidates = @('status', 'on', 'off', 'ui', 'tray', 'shell', 'run', 'start')
    } else {
        $sub = $tokens[0].ToLowerInvariant()
        $rest = if ($tokens.Count -gt 1) { @($tokens[1..($tokens.Count - 1)]) } else { @() }
        switch ($sub) {
            'shell' {
                $hasRegion = [bool]($rest | Where-Object { $_ -ieq '-US' -or $_ -ieq '-SG' })
                $hasNoEnv  = [bool]($rest | Where-Object { $_ -ieq '-NoEnv' })
                if (-not $hasRegion) { $candidates += '-US', '-SG' }
                if (-not $hasNoEnv)  { $candidates += '-NoEnv' }
            }
            { $_ -in 'run', 'start' } {
                $afterTarget = $false
                $hasNoEnv = $false
                foreach ($t in $rest) {
                    if ($t -eq '--') { $afterTarget = $true; break }
                    if ($t -ieq '-NoEnv') { $hasNoEnv = $true; continue }
                    $afterTarget = $true
                    break
                }
                # 仅在用户输入 '-' 前缀时补全选项，空词时留给 PowerShell 原生文件路径/命令补全回退
                if (-not $afterTarget -and $cleanWord.StartsWith('-', [System.StringComparison]::Ordinal)) {
                    if (-not $hasNoEnv) { $candidates += '-NoEnv' }
                    $candidates += '--'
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
