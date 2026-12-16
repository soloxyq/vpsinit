#requires -Version 7.3
# Windows 11 原生单会话透明代理 (ProxiFyre) 6 项对照真机验收脚本
# 前提: ProxiFyreService 已开启 (xq_wintun on)，本脚本只读探测网络路径并自动脱敏展示公网 IP

$ErrorActionPreference = "Stop"
. (Join-Path $PSScriptRoot "xq_wintun.ps1")

function Mask-Ip([string]$Ip) {
    if (-not $Ip) { return "<empty>" }
    $t = $Ip.Trim()
    if ($t -match '^(\d+)\.(\d+)\.\d+\.\d+$') {
        return "$($Matches[1]).$($Matches[2]).*.*"
    }
    if ($t -match '^([0-9a-fA-F]+:[0-9a-fA-F]+):') {
        return "$($Matches[1]):* (IPv6)"
    }
    return $t
}

function Test-ValidIpv4([string]$Value) {
    if ([string]::IsNullOrWhiteSpace($Value)) { return $false }
    $t = $Value.Trim()
    if ($t -match '[\r\n]' -or $t -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { return $false }
    $parsed = $null
    return ([System.Net.IPAddress]::TryParse($t, [ref]$parsed) -and $parsed.AddressFamily -eq [System.Net.Sockets.AddressFamily]::InterNetwork)
}

$svc = Get-Service -Name "ProxiFyreService" -ErrorAction SilentlyContinue
if (-not $svc -or $svc.Status -ne "Running") {
    throw "ProxiFyreService 未运行，请先执行: xq_wintun on"
}

# 确保本验收脚本运行在普通直连进程树中，否则第 1/3/4 项“宿主普通进程”也会被当前父壳（含槽位启动壳 xq-tun-run-<port>.exe）透明代理而失去对照基准
$checkPid = $PID
$visitedPids = [System.Collections.Generic.HashSet[int]]::new()
while ($checkPid -and $visitedPids.Add([int]$checkPid)) {
    $anc = Get-CimInstance Win32_Process -Filter "ProcessId=$checkPid" -ErrorAction SilentlyContinue
    if (-not $anc) { break }
    if ($anc.Name -match '^xq-tun-run(?:-\d+)?\.exe$') {
        throw "当前终端本身处于 $($anc.Name) (PID $($anc.ProcessId)) 透明代理进程树内；请在普通直连 PowerShell 窗口运行 verify.ps1 以验证直连 vs 代理对照。"
    }
    $checkPid = $anc.ParentProcessId
}

$pyProbePath = Join-Path ([System.IO.Path]::GetTempPath()) "xq_wintun_probe.py"
$pyCode = @'
import os, sys, socket, ssl, struct

mode = sys.argv[1]

def clear_proxy_env():
    for k in list(os.environ.keys()):
        if 'proxy' in k.lower():
            os.environ.pop(k, None)

clear_proxy_env()

if mode == "tcp_ip":
    endpoints = [
        ("icanhazip.com", "/"),
        ("checkip.amazonaws.com", "/"),
        ("ifconfig.me", "/ip"),
    ]
    last_err = None
    for host, path in endpoints:
        try:
            ctx = ssl.create_default_context()
            # Force IPv4 to measure clean IPv4 TCP egress
            infos = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
            ip = infos[0][4][0]
            with socket.create_connection((ip, 443), timeout=6) as raw:
                with ctx.wrap_socket(raw, server_hostname=host) as s:
                    req = f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: curl/8.0\r\nConnection: close\r\n\r\n"
                    s.sendall(req.encode())
                    data = b""
                    while True:
                        chunk = s.recv(4096)
                        if not chunk:
                            break
                        data += chunk
            body = data.split(b"\r\n\r\n", 1)[1].decode("utf-8", "ignore").strip().splitlines()[0].strip()
            if body:
                print(body)
                sys.exit(0)
        except Exception as e:
            last_err = e
    print(f"ERR:{last_err}")
    sys.exit(1)

elif mode == "udp_stun":
    servers = [
        ("stun.cloudflare.com", 3478),
        ("stun.l.google.com", 19302),
    ]
    last_err = None
    for host, port in servers:
        try:
            infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_DGRAM)
            addr = infos[0][4]
            tid = os.urandom(12)
            pkt = struct.pack("!HHI", 0x0001, 0, 0x2112A442) + tid
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.settimeout(5)
            sock.sendto(pkt, addr)
            resp, _ = sock.recvfrom(512)
            sock.close()
            pos = 20
            while pos + 4 <= len(resp):
                atype, alen = struct.unpack("!HH", resp[pos:pos+4])
                val = resp[pos+4:pos+4+alen]
                if atype == 0x0020 and alen >= 8 and val[1] == 0x01:
                    xport = struct.unpack("!H", val[2:4])[0] ^ 0x2112
                    raw_ip = struct.unpack("!I", val[4:8])[0] ^ 0x2112A442
                    ip_str = socket.inet_ntoa(struct.pack("!I", raw_ip))
                    print(ip_str)
                    sys.exit(0)
                elif atype == 0x0001 and alen >= 8 and val[1] == 0x01:
                    ip_str = socket.inet_ntoa(val[4:8])
                    print(ip_str)
                    sys.exit(0)
                pos += 4 + ((alen + 3) & ~3)
        except Exception as e:
            last_err = e
    print(f"ERR:{last_err}")
    sys.exit(1)

elif mode == "ipv6_connect":
    # 依次尝试国内与国际公网 IPv6 443 端点，确保在宿主有公网 IPv6 时能建立正反对照
    targets = [
        ("2400:3200::1", 443),        # Alibaba Public DNS DoH IPv6
        ("2402:4e00::", 443),         # DNSPod Public DNS IPv6
        ("2606:4700:4700::1111", 443) # Cloudflare IPv6
    ]
    last_err = None
    for addr, port in targets:
        try:
            s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            s.settimeout(2.5)
            s.connect((addr, port))
            s.close()
            print(f"CONNECTED({addr})")
            sys.exit(0)
        except Exception as e:
            last_err = f"{type(e).__name__}:{e}"
            try:
                s.close()
            except Exception:
                pass
    print(f"BLOCKED:{last_err}")
    sys.exit(2)

elif mode == "lan_probe":
    # 对另一台局域网主机逐端口探测，输出形如 "80=HTTP 9=REFUSED"，供普通进程与代理会话对照
    target = sys.argv[2]

    def probe(port, payload=None):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(5)
        try:
            try:
                s.connect((target, port))
            except ConnectionRefusedError:
                return "REFUSED"
            except socket.timeout:
                return "TIMEOUT"
            except OSError as e:
                return f"ERR:{type(e).__name__}"
            try:
                if payload:
                    s.sendall(payload)
                    if s.recv(16).startswith(b"HTTP/"):
                        return "HTTP"
            except OSError:
                pass
            return "OPEN"
        finally:
            s.close()

    http = probe(80, f"GET / HTTP/1.0\r\nHost: {target}\r\n\r\n".encode())
    print(f"80={http} 9={probe(9)}")
    sys.exit(0)
'@
[System.IO.File]::WriteAllText($pyProbePath, $pyCode, [System.Text.UTF8Encoding]::new($false))

$passCount = 0
$failCount = 0
$unverifiedCount = 0
function Report-Check([bool]$Ok, [string]$Title, [string]$Detail) {
    if ($Ok) {
        $script:passCount++
        Write-Host ("  [PASS] {0} -> {1}" -f $Title, $Detail) -ForegroundColor Green
    } else {
        $script:failCount++
        Write-Host ("  [FAIL] {0} -> {1}" -f $Title, $Detail) -ForegroundColor Red
    }
}
function Report-Unverified([string]$Title, [string]$Detail) {
    $script:unverifiedCount++
    Write-Host ("  [UNVERIFIED] {0} -> {1}" -f $Title, $Detail) -ForegroundColor Yellow
}

Write-Host "=== Windows 11 原生单会话透明代理 (ProxiFyre) 6 项真机对照验收 ===" -ForegroundColor Cyan

# 1. 普通窗口裸 TCP 直连对照
$global:LASTEXITCODE = 0
$directTcp = (& python $pyProbePath "tcp_ip" 2>&1 | Out-String).Trim()
$exit1 = $LASTEXITCODE
$ok1 = ($exit1 -eq 0 -and (Test-ValidIpv4 $directTcp))
Report-Check $ok1 "1. 宿主普通进程裸 TCP 保持直连" ("直连出口=" + (Mask-Ip $directTcp))

# 2. 代理会话裸 TCP (清空全部环境变量)
$global:LASTEXITCODE = 0
$proxyTcp = (xq_wintun run -NoEnv python $pyProbePath "tcp_ip" 2>&1 | Out-String).Trim()
$exit2 = $LASTEXITCODE
$validProxyTcp = ($exit2 -eq 0 -and (Test-ValidIpv4 $proxyTcp))
$ok2 = ($ok1 -and $validProxyTcp -and $proxyTcp -ne $directTcp)
$detail2 = "代理出口=" + (Mask-Ip $proxyTcp) + $(if (-not $validProxyTcp) { " (非有效 IPv4 响应!)" } elseif ($proxyTcp -ne $directTcp) { " (!= 直连出口)" } else { " (与直连相同!)" })
Report-Check $ok2 "2. 代理会话裸 TCP (-NoEnv) 透明走代理" $detail2

# 3. 裸 UDP (STUN) 宿主机直连 vs 代理会话透明转发对照
$global:LASTEXITCODE = 0
$directUdp = (& python $pyProbePath "udp_stun" 2>&1 | Out-String).Trim()
$exit3d = $LASTEXITCODE
$global:LASTEXITCODE = 0
$proxyUdp  = (xq_wintun run -NoEnv python $pyProbePath "udp_stun" 2>&1 | Out-String).Trim()
$exit3p = $LASTEXITCODE
$validDirectUdp = ($exit3d -eq 0 -and (Test-ValidIpv4 $directUdp))
$validProxyUdp  = ($exit3p -eq 0 -and (Test-ValidIpv4 $proxyUdp))
$ok3 = ($ok1 -and $validDirectUdp -and $validProxyUdp -and $proxyUdp -ne $directUdp -and $proxyUdp -ne $directTcp)
$sameAsTcp = if (-not $validProxyUdp) { "代理 UDP 探测无效" } elseif ($validProxyTcp -and $proxyUdp -eq $proxyTcp) { "与代理 TCP 出口一致" } else { "代理 UDP 出口=" + (Mask-Ip $proxyUdp) }
Report-Check $ok3 "3. 代理会话裸 UDP STUN (-NoEnv) 透明走 SOCKS5 UDP" ("普通进程 UDP=" + (Mask-Ip $directUdp) + " | 代理进程 UDP=" + (Mask-Ip $proxyUdp) + " ($sameAsTcp)")

# 4. 公网 IPv6 防泄漏对照 (要求宿主机本身具备可用公网 IPv6 才判 PASS，否则标 UNVERIFIED)
$hostV6  = (& python $pyProbePath "ipv6_connect" 2>&1 | Out-String).Trim()
$proxyV6 = (xq_wintun run -NoEnv python $pyProbePath "ipv6_connect" 2>&1 | Out-String).Trim()
if ($hostV6 -match '^CONNECTED\(') {
    $ok4 = ($proxyV6 -match '^BLOCKED:')
    Report-Check $ok4 "4. 代理会话公网 IPv6 阻断防泄漏" ("宿主普通进程 IPv6=$hostV6 | 代理会话 IPv6=$proxyV6")
} elseif ($proxyV6 -match '^CONNECTED\(') {
    Report-Check $false "4. 代理会话公网 IPv6 阻断防泄漏" ("代理会话 IPv6 发生连接泄漏! ($proxyV6)")
} else {
    Report-Unverified "4. 代理会话公网 IPv6 阻断防泄漏" ("宿主机当前无可用公网 IPv6 ($hostV6)，跳过正反对照 (代理会话=$proxyV6)")
}

# 5. 局域网直连 bypassLan 对照：对端必须是另一台局域网主机 (这里用物理网卡的默认网关)。
#    发往本机自身地址的流量由协议栈本地回环、不经过 NDIS 过滤层，测不出 bypassLan；
#    同时过滤 WSL / Hyper-V 虚拟网卡，避免误选到虚拟交换机网关导致漏测或误判。
$physIfIndexes = @(Get-NetAdapter -ErrorAction SilentlyContinue | Where-Object {
    $_.Status -eq 'Up' -and (-not $_.Virtual) -and $_.Name -notmatch '^(vEthernet|WSL)' -and $_.InterfaceDescription -notmatch 'Hyper-V|Virtual|WSL|TAP|Wintun'
} | ForEach-Object { $_.ifIndex })
$defaultRoutes = @(Get-NetRoute -DestinationPrefix "0.0.0.0/0" -ErrorAction SilentlyContinue |
    Where-Object { $_.NextHop -and $_.NextHop -ne '0.0.0.0' } |
    Sort-Object { [int]$_.RouteMetric + [int]$_.InterfaceMetric }, RouteMetric, InterfaceMetric)
$chosenRoute = if ($physIfIndexes.Count -gt 0) {
    $defaultRoutes | Where-Object { $_.InterfaceIndex -in $physIfIndexes } | Select-Object -First 1
} else {
    $null
}
if (-not $chosenRoute) {
    $chosenRoute = $defaultRoutes | Where-Object { $_.InterfaceAlias -notmatch '^(vEthernet|WSL)' } | Select-Object -First 1
}
$gateway = if ($chosenRoute) { $chosenRoute.NextHop } else { $null }
if ($gateway -match '^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|169\.254\.)') {
    $hostLan  = (& python $pyProbePath "lan_probe" $gateway 2>&1 | Out-String).Trim()
    $proxyLan = (xq_wintun run -NoEnv python $pyProbePath "lan_probe" $gateway 2>&1 | Out-String).Trim()
    $detail5 = "网关 $gateway 普通进程=[$hostLan] | 代理会话=[$proxyLan]"
    # 只有网关亲自给出的信号才算证据：HTTP 响应，或关闭端口的拒绝。被重定向的连接总是先连上 ProxiFyre 本地监听，关闭的端口会变成 OPEN
    if ($hostLan -match '=(HTTP|REFUSED)\b') {
        Report-Check ($proxyLan -eq $hostLan) "5. 代理会话局域网直连 (bypassLan)" $detail5
    } else {
        Report-Unverified "5. 代理会话局域网直连 (bypassLan)" ("网关未返回 HTTP 响应或端口拒绝，无法判定 ($detail5)")
    }
} else {
    Report-Unverified "5. 代理会话局域网直连 (bypassLan)" "默认网关 ($gateway) 不在 bypassLan 覆盖的私网 IPv4 段内，无局域网对端可测"
}

# 6. 三级子进程树继承 (xq-tun-run -> pwsh -> cmd -> python)
$nestedCmd = "cmd /c python `"$pyProbePath`" tcp_ip"
$global:LASTEXITCODE = 0
$nestedIp = (xq_wintun run -NoEnv pwsh -NoLogo -NoProfile -Command $nestedCmd 2>&1 | Out-String).Trim()
$exit6 = $LASTEXITCODE
$ok6 = ($ok2 -and $exit6 -eq 0 -and (Test-ValidIpv4 $nestedIp) -and $nestedIp -eq $proxyTcp)
Report-Check $ok6 "6. 多级子进程树继承 (xq-tun-run -> pwsh -> cmd -> python)" ("三级子进程出口=" + (Mask-Ip $nestedIp))

Remove-Item -LiteralPath $pyProbePath -Force -ErrorAction SilentlyContinue

Write-Host "------------------------------------------------------------"
if ($failCount -eq 0 -and $unverifiedCount -eq 0) {
    Write-Host "[ALL PASS] $passCount 项全部通过 (0 项未核实, 0 项失败)!" -ForegroundColor Green
    exit 0
} elseif ($failCount -eq 0) {
    Write-Host "[PARTIAL] 通过 $passCount 项，未核实 $unverifiedCount 项，失败 0 项。" -ForegroundColor Yellow
    exit 2
} else {
    Write-Host "[FAILED] 通过 $passCount 项，未核实 $unverifiedCount 项，失败 $failCount 项。" -ForegroundColor Red
    exit 1
}
