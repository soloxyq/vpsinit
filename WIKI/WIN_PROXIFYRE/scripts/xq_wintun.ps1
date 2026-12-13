# ProxiFyre 单终端进程树透明代理控制函数 (Windows 11 原生)
# 用法:
#   xq_wintun on [-ServiceOnly] [-NoEnv]     # 开启服务并在当前窗口原地进入 [TUN] 透明代理会话 (-ServiceOnly 仅开后台服务)
#   xq_wintun off [-KeepShell]               # 停止后台服务，若当前在 [TUN] 会话内则自动退回原直连窗口
#   xq_wintun status                         # 免提权查看驱动、服务、托盘、配置、上游握手及当前窗口状态
#   xq_wintun ui                             # 打开右下角托盘配置界面 (代理出口 + app-config.json 热重载)
#   xq_wintun shell [-NoEnv]                 # 在服务已开启时，让当前窗口进入 [TUN] 透明代理会话 (输入 exit 仅当前窗口退回直连)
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
    $client = [System.Net.Sockets.TcpClient]::new()
    try {
        if (-not $client.ConnectAsync($ProxyHost, $ProxyPort).Wait($TimeoutMs)) {
            $result.Error = "TCP connect timeout (${TimeoutMs}ms)"
            return [pscustomobject]$result
        }
        $result.Reachable = $true
        $stream = $client.GetStream()
        $stream.ReadTimeout = $TimeoutMs
        $stream.WriteTimeout = $TimeoutMs

        # 1. SOCKS5 greeting (no-auth: 0x05 0x01 0x00)
        $greet = [byte[]](0x05, 0x01, 0x00)
        $stream.Write($greet, 0, $greet.Length)
        $resp = New-Object byte[] 2
        $read = $stream.Read($resp, 0, 2)
        if ($read -lt 2 -or $resp[0] -ne 0x05 -or $resp[1] -ne 0x00) {
            $result.Error = "SOCKS5 auth handshake rejected"
            return [pscustomobject]$result
        }
        $result.Socks5Tcp = $true

        # 2. SOCKS5 UDP ASSOCIATE (0x05 0x03 0x00 0x01 0.0.0.0:0)
        $udpReq = [byte[]](0x05, 0x03, 0x00, 0x01, 0, 0, 0, 0, 0, 0)
        $stream.Write($udpReq, 0, $udpReq.Length)
        $udpResp = New-Object byte[] 32
        $uRead = $stream.Read($udpResp, 0, $udpResp.Length)
        if ($uRead -ge 10 -and $udpResp[0] -eq 0x05 -and $udpResp[1] -eq 0x00) {
            $result.UdpAssociate = $true
            if ($udpResp[3] -eq 0x01) {
                $ip = "$($udpResp[4]).$($udpResp[5]).$($udpResp[6]).$($udpResp[7])"
                $port = ([int]$udpResp[8] -shl 8) -bor [int]$udpResp[9]
                $result.RelayEndpoint = "${ip}:${port}"
            }
        } else {
            $result.Error = "UDP ASSOCIATE unsupported or rejected"
        }
    } catch {
        $result.Error = $_.Exception.Message
    } finally {
        $client.Dispose()
    }
    return [pscustomobject]$result
}

function Test-XqProxiFyreConfig {
    param(
        [string]$ConfigPath = "C:\Program Files\ProxiFyre\app-config.json",
        [string]$LauncherPath = (Join-Path $env:LOCALAPPDATA "xq-wintun\xq-tun-run.exe")
    )
    if (-not (Test-Path -LiteralPath $ConfigPath)) {
        return [pscustomobject]@{ Valid = $false; Reason = "配置文件不存在: $ConfigPath" }
    }
    if (-not (Test-Path -LiteralPath $LauncherPath)) {
        return [pscustomobject]@{ Valid = $false; Reason = "启动壳不存在: $LauncherPath" }
    }
    try {
        $rawJson = Get-Content -LiteralPath $ConfigPath -Raw -Encoding UTF8
        if ([string]::IsNullOrWhiteSpace($rawJson)) {
            return [pscustomobject]@{ Valid = $false; Reason = "配置内容不能为空" }
        }
        # PS 7 默认会把只有一个元素的顶层数组展开成对象。
        if ($PSVersionTable.PSVersion.Major -ge 7) {
            $cfg = ConvertFrom-Json -InputObject $rawJson -NoEnumerate -ErrorAction Stop
        } else {
            $cfg = ConvertFrom-Json -InputObject $rawJson -ErrorAction Stop
        }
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

    return [pscustomobject]@{
        Valid           = $true
        Reason          = "OK"
        Host            = $epHost
        Port            = $epPort
        Endpoint        = "${epHost}:${epPort}"
        AddressFamilies = ($rule.supportedAddressFamilies -join ",")
        DnsMode         = $(if ($cfg.PSObject.Properties['dns'] -and $cfg.dns -and $cfg.dns.PSObject.Properties['mode'] -and $cfg.dns.mode) { $cfg.dns.mode } else { "Direct" })
        AppCount        = $rule.appNames.Count
    }
}

function Start-XqTrayIfAvailable {
    param([switch]$OpenWindow)
    $trayExe = Join-Path $env:LOCALAPPDATA "xq-wintun\xq-tun-tray.exe"
    if (-not (Test-Path -LiteralPath $trayExe)) { return }
    if ($OpenWindow) {
        Start-Process -FilePath $trayExe -ArgumentList "--open" | Out-Null
    } else {
        $existing = Get-Process -Name "xq-tun-tray" -ErrorAction SilentlyContinue
        if (-not $existing) {
            Start-Process -FilePath $trayExe | Out-Null
        }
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

function Set-XqProcessEnvVar {
    param([string]$Name, [string]$Value)
    if ([string]::IsNullOrEmpty($Value)) {
        Remove-Item -LiteralPath "Env:\$Name" -ErrorAction SilentlyContinue
    } else {
        [Environment]::SetEnvironmentVariable($Name, $Value, "Process")
    }
}

function Enter-XqWinTunSubShell {
    param(
        [string]$LauncherPath,
        [string]$ProxyHost,
        [int]$ProxyPort,
        [bool]$NoEnv
    )
    $currentShell = (Get-Process -Id $PID).Path
    if (-not $currentShell) {
        $currentShell = if ($PSVersionTable.PSEdition -eq "Core") { "pwsh.exe" } else { "powershell.exe" }
    }

    $envKeys = @("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "TZ")
    $saved = @{}
    if ($NoEnv) {
        foreach ($k in $envKeys) { $saved[$k] = [Environment]::GetEnvironmentVariable($k, "Process") }
    }
    $savedTitle = $null
    try { $savedTitle = $Host.UI.RawUI.WindowTitle } catch { }

    try {
        if ($NoEnv) {
            foreach ($k in $envKeys) { Set-XqProcessEnvVar -Name $k -Value $null }
        }
        try {
            if ($savedTitle -and $savedTitle -notmatch '^\[TUN\]') {
                $Host.UI.RawUI.WindowTitle = "[TUN] $savedTitle"
            }
        } catch { }

        Write-Host "[OK] 当前窗口已进入 [TUN] 透明代理会话 -> ${ProxyHost}:${ProxyPort} (输入 exit 仅当前窗口退回直连；输入 xq_wintun off 停服务并退回)" -ForegroundColor Green
        & $LauncherPath "--" $currentShell "-NoLogo"
        Write-Host "[OK] 当前窗口已退出 [TUN] 透明代理会话，恢复直连。" -ForegroundColor DarkGray
    } finally {
        if ($NoEnv) {
            foreach ($k in $envKeys) { Set-XqProcessEnvVar -Name $k -Value $saved[$k] }
        }
        try { if ($null -ne $savedTitle) { $Host.UI.RawUI.WindowTitle = $savedTitle } } catch { }
    }
}

# 当处于 xq-tun-run 透明代理子进程树内时，无损为提示符加上青色 [TUN] 前缀（兼容 oh-my-posh 与反复 . $PROFILE 重载）；服务未运行时改为红色 [TUN-OFF]
if ($env:XQ_WINTUN_ACTIVE -eq "1") {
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
            # 服务一停，本窗口的新连接就是直连；前缀要跟着变，不能只凭环境变量
            $svc = Get-Service -Name "ProxiFyreService" -ErrorAction Ignore
            if ($svc -and $svc.Status -eq "Running") {
                return "${esc}[96m[TUN]${esc}[0m $rendered"
            }
            return "${esc}[91m[TUN-OFF]${esc}[0m $rendered"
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
    $ServiceOnly = $false
    $KeepShell = $false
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
    } else {
        for ($i = 1; $i -lt $args.Count; $i++) {
            $tok = [string]$args[$i]
            if ($tok -ieq "-NoEnv") { $NoEnv = $true }
            elseif ($tok -ieq "-ServiceOnly") { $ServiceOnly = $true }
            elseif ($tok -ieq "-KeepShell") { $KeepShell = $true }
        }
    }

    $launcher = Join-Path $env:LOCALAPPDATA "xq-wintun\xq-tun-run.exe"
    $trayExe  = Join-Path $env:LOCALAPPDATA "xq-wintun\xq-tun-tray.exe"
    $cfgPath  = "C:\Program Files\ProxiFyre\app-config.json"

    $fallbackHost = if ($XqProxyHost) { $XqProxyHost } else { "127.0.0.1" }
    $fallbackPort = if ($XqProxyPort) { [int]$XqProxyPort } else { 3066 }

    switch ($Action) {
        "status" {
            $ndis = Get-Service -Name "NDISRD" -ErrorAction SilentlyContinue
            $svc  = Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue
            $pxf  = Get-Service -Name "ProxifierDrv" -ErrorAction SilentlyContinue
            $trayProc = Get-Process -Name "xq-tun-tray" -ErrorAction SilentlyContinue | Select-Object -First 1
            $drvFile = Join-Path $env:WINDIR "System32\drivers\ndisrd.sys"
            $drvVer = if (Test-Path $drvFile) { (Get-Item $drvFile).VersionInfo.FileVersion } else { "未安装" }

            $cfgCheck  = Test-XqProxiFyreConfig -ConfigPath $cfgPath -LauncherPath $launcher
            $proxyHost = if ($cfgCheck.Valid) { $cfgCheck.Host } else { $fallbackHost }
            $proxyPort = if ($cfgCheck.Valid) { $cfgCheck.Port } else { $fallbackPort }
            $upCheck   = Test-XqSocks5Upstream -ProxyHost $proxyHost -ProxyPort $proxyPort

            $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
            $etwText = "UNVERIFIED (需管理员权限查询 ETW)"
            if ($isAdmin) {
                $null = & logman.exe query "ProxiFyreProcessTree" -ets 2>&1
                $etwText = if ($LASTEXITCODE -eq 0) { "Running" } else { "Not running" }
            }

            $inSession = ($env:XQ_WINTUN_ACTIVE -eq "1")
            $windowText = if (-not $inSession) {
                "DIRECT (普通直连窗口)"
            } elseif ($svc -and $svc.Status -eq "Running") {
                "ACTIVE (在 [TUN] 透明代理进程树内, RootPID=$($env:XQ_WINTUN_ROOT_PID))"
            } else {
                "DIRECT (在 [TUN] 进程树内, RootPID=$($env:XQ_WINTUN_ROOT_PID)，但 ProxiFyreService 未运行，新连接为直连)"
            }
            Write-Host "=== xq_wintun 状态检查 ===" -ForegroundColor Cyan
            Write-Host ("  NDISRD 驱动     : {0} (ndisrd.sys: {1})" -f $(if ($ndis) { "$($ndis.Status) [$($ndis.StartType)]" } else { "未注册" }), $drvVer)
            Write-Host ("  ProxiFyreService: {0}" -f $(if ($svc) { "$($svc.Status) [$($svc.StartType)]" } else { "未安装" }))
            Write-Host ("  右下角状态托盘  : {0}" -f $(if ($trayProc) { "Running (PID $($trayProc.Id))" } else { "未运行" }))
            Write-Host ("  ETW 进程树会话  : {0}" -f $etwText)
            Write-Host ("  启动壳          : {0} ({1})" -f $launcher, $(if (Test-Path $launcher) { "已就绪" } else { "缺失" }))
            Write-Host ("  规则配置        : {0}" -f $(if ($cfgCheck.Valid) { "PASS ($($cfgCheck.Endpoint), Addr=$($cfgCheck.AddressFamilies), DNS=$($cfgCheck.DnsMode), Apps=$($cfgCheck.AppCount))" } else { "FAIL - $($cfgCheck.Reason)" }))
            Write-Host ("  上游连通性      : {0}" -f $(if ($upCheck.Socks5Tcp -and $upCheck.UdpAssociate) { "PASS (${proxyHost}:${proxyPort} SOCKS5 TCP+UDP, relay=$($upCheck.RelayEndpoint))" } else { "FAIL (${proxyHost}:${proxyPort}) - $($upCheck.Error)" }))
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
            if ($svc.Status -ne "Running") {
                try {
                    Invoke-XqServiceControl -Operation "Start"
                    $svc.Refresh()
                    $svc.WaitForStatus("Running", [TimeSpan]::FromSeconds(10))
                    Start-Sleep -Milliseconds 300
                    $svc.Refresh()
                } catch {
                    Write-Host "[X] 启动 ProxiFyreService 失败或超时，已阻止进入代理终端: $($_.Exception.Message)" -ForegroundColor Red
                    return
                }
            }
            $svc.Refresh()
            if ($svc.Status -ne "Running") {
                Write-Host "[X] ProxiFyreService 未处于 Running 状态 (当前: $($svc.Status))，已阻止进入 [TUN] 终端以防直连" -ForegroundColor Red
                return
            }
            Start-XqTrayIfAvailable

            if ($ServiceOnly) {
                Write-Host "[OK] ProxiFyreService 已在后台开启 -> ${proxyHost}:${proxyPort} (右下角托盘已就绪)" -ForegroundColor Green
                return
            }
            if ($env:XQ_WINTUN_ACTIVE -eq "1") {
                if ($NoEnv) {
                    Write-Host "[!] 当前窗口已在 [TUN] 会话内 (RootPID=$($env:XQ_WINTUN_ROOT_PID))，无法对已运行的当前 Shell 追溯应用 -NoEnv；如需清除当前窗口显式代理变量请运行 xq_proxyoff / xq_unsetproxy，或 exit 后重新执行 xq_wintun on -NoEnv" -ForegroundColor Yellow
                } else {
                    Write-Host "[OK] ProxiFyreService 运行中 -> ${proxyHost}:${proxyPort}，当前窗口已在 [TUN] 透明代理会话内 (RootPID=$($env:XQ_WINTUN_ROOT_PID))" -ForegroundColor Green
                }
                return
            }
            Enter-XqWinTunSubShell -LauncherPath $launcher -ProxyHost $proxyHost -ProxyPort $proxyPort -NoEnv $NoEnv
        }

        "off" {
            $svc = Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue
            if (-not $svc) {
                Write-Host "[!] ProxiFyreService 未安装" -ForegroundColor Yellow
                return
            }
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
            Write-Host "[OK] ProxiFyreService 已停止 (右下角托盘将自动收起退出)" -ForegroundColor Yellow

            if (-not $KeepShell -and $env:XQ_WINTUN_ACTIVE -eq "1") {
                $Host.SetShouldExit(0)
            }
        }

        "shell" {
            $svc = Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue
            if (-not $svc -or $svc.Status -ne "Running") {
                Write-Host "[X] ProxiFyreService 当前未运行，拒绝启动 (防止静默直连)。可直接运行 xq_wintun on 一键开启并进入" -ForegroundColor Red
                return
            }
            $cfgCheck = Test-XqProxiFyreConfig -ConfigPath $cfgPath -LauncherPath $launcher
            if (-not $cfgCheck.Valid) {
                Write-Host "[X] 配置校验失败，拒绝启动: $($cfgCheck.Reason)" -ForegroundColor Red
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
                if ($NoEnv) {
                    Write-Host "[!] 当前窗口已在 [TUN] 会话内 (RootPID=$($env:XQ_WINTUN_ROOT_PID))，无法对已运行的当前 Shell 追溯应用 -NoEnv；如需清除当前窗口显式代理变量请运行 xq_proxyoff / xq_unsetproxy，或 exit 后重新执行 xq_wintun shell -NoEnv" -ForegroundColor Yellow
                } else {
                    Write-Host "[OK] 当前窗口已在 [TUN] 透明代理会话内 (RootPID=$($env:XQ_WINTUN_ROOT_PID))" -ForegroundColor Green
                }
                return
            }
            if ((Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue).Status -ne "Running") {
                Write-Host "[X] ProxiFyreService 尚未就绪，已取消启动终端。" -ForegroundColor Red
                return
            }
            Start-XqTrayIfAvailable
            Enter-XqWinTunSubShell -LauncherPath $launcher -ProxyHost $proxyHost -ProxyPort $proxyPort -NoEnv $NoEnv
        }

        { $_ -in "run", "start" } {
            $svc = Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue
            if (-not $svc -or $svc.Status -ne "Running") {
                Write-Host "[X] ProxiFyreService 当前未运行，拒绝启动 (防止静默直连)。请先运行: xq_wintun on -ServiceOnly (或 xq_wintun on)" -ForegroundColor Red
                return
            }
            $cfgCheck = Test-XqProxiFyreConfig -ConfigPath $cfgPath -LauncherPath $launcher
            if (-not $cfgCheck.Valid) {
                Write-Host "[X] 配置校验失败，拒绝启动: $($cfgCheck.Reason)" -ForegroundColor Red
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

            if ((Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue).Status -ne "Running") {
                Write-Host "[X] ProxiFyreService 尚未就绪，已取消启动程序。" -ForegroundColor Red
                return
            }
            Start-XqTrayIfAvailable

            $envKeys = @("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "TZ")
            $saved = @{}
            if ($NoEnv) {
                foreach ($k in $envKeys) { $saved[$k] = [Environment]::GetEnvironmentVariable($k, "Process") }
            }

            try {
                if ($NoEnv) {
                    foreach ($k in $envKeys) { Set-XqProcessEnvVar -Name $k -Value $null }
                }

                if ($Action -eq "run") {
                    # 旧式参数传递会丢掉空字符串，也不会转义带空格路径末尾的反斜杠。
                    if ($PSVersionTable.PSVersion -lt [version]'7.3' -or $PSNativeCommandArgumentPassing -eq 'Legacy') {
                        $CommandArgs = @($CommandArgs | ForEach-Object { Format-XqWin32Arg $_ })
                    }
                    & $launcher "--" @CommandArgs
                } else {
                    $formattedArgs = (@("--") + $CommandArgs | ForEach-Object { Format-XqWin32Arg $_ }) -join " "
                    $bgProc = Start-Process -FilePath $launcher -ArgumentList $formattedArgs -WindowStyle Hidden -PassThru
                    Write-Host ("[OK] 已在透明代理进程树后台启动 (RootPID={0}) -> {1}" -f $bgProc.Id, ($CommandArgs -join " ")) -ForegroundColor Green
                }
            } finally {
                if ($NoEnv) {
                    foreach ($k in $envKeys) { Set-XqProcessEnvVar -Name $k -Value $saved[$k] }
                }
            }
        }
    }
}
