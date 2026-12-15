#requires -Version 7.3
# Called by test_win_proxifyre.ps1 with the compiled Framework tray tests.
param([Parameter(Mandatory)][string]$TrayExe)
$ErrorActionPreference = 'Stop'
$active = $env:XQ_WINTUN_ACTIVE
try {
    $env:XQ_WINTUN_ACTIVE = $null
    . (Join-Path $PSScriptRoot '..\WIKI\WIN_PROXIFYRE\scripts\xq_wintun.ps1')
} finally {
    $env:XQ_WINTUN_ACTIVE = $active
}

# Use a real loopback stream for both probes. Never forward CONNECT or contact a public server.
$serve = {
    param($listener, $case, $tray)
    $ErrorActionPreference = 'Stop'
    function Read-Request([int]$Length) {
        $bytes = [byte[]]::new($Length)
        $stream.ReadExactly($bytes, 0, $Length)
        return ,$bytes
    }
    $steps = @('udp')
    if ($tray -and $case.Http) { $steps += 'http' }
    if ($case.Reject) { $steps += 'connect' }
    if ($case.Connect) { $steps = @('connect') }
    foreach ($step in $steps) {
        $client = $listener.AcceptTcpClient()
        try {
            $client.NoDelay = $true
            $stream = $client.GetStream()
            $stream.ReadTimeout = 3500
            if ($step -eq 'http') {
                if ([Text.Encoding]::ASCII.GetString((Read-Request 7)) -ne 'CONNECT') { throw 'Missing HTTP probe' }
                $stream.Write([Text.Encoding]::ASCII.GetBytes('HTTP/1.1 502'))
                # Read the rest of the request until the probe hangs up. Closing with unread data resets the
                # connection, and the probe could lose the reply.
                try { while ($stream.ReadByte() -ge 0) { } } catch { }
                continue
            }
            if (((Read-Request 3) -join ',') -ne '5,1,0') { throw "Invalid $step greeting" }
            $stream.WriteByte(5)
            Start-Sleep -Milliseconds 20
            if ($step -eq 'connect' -and $case.Reject) {
                $stream.WriteByte(255)
                if ($stream.ReadByte() -ne -1) { throw 'CONNECT sent after a rejected greeting' }
                continue
            }
            $stream.WriteByte(0)
            if ($step -eq 'connect') {
                $header = Read-Request 5
                if ($header[1] -ne 1 -or $header[3] -ne 3) { throw 'Invalid CONNECT' }
                $null = Read-Request ($header[4] + 2)
            } elseif ((Read-Request 10)[1] -ne 3) { throw 'Invalid UDP ASSOCIATE' }

            if ($case.Silent) {
                # Answer nothing. Hang up after 3.5 s so a probe without a timeout fails the check instead of hanging.
                try { $null = $stream.ReadByte() } catch { }
            } elseif ($case.Slow) {
                # The whole reply takes >1 s. Every individual byte arrives before the 350 ms timeout.
                foreach ($byte in $case.Reply) {
                    try { $stream.WriteByte($byte) } catch { break }
                    Start-Sleep -Milliseconds 120
                }
            } elseif ($case.Split) {
                $stream.Write($case.Reply, 0, 4)
                Start-Sleep -Milliseconds 20
                $stream.Write($case.Reply, 4, $case.Reply.Length - 4)
            } else {
                $stream.Write($case.Reply, 0, $case.Reply.Length)
            }
        } finally {
            $client.Dispose()
        }
    }
}

function Test-SocksReply($case, [bool]$tray) {
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
    $listener.Start()
    $port = $listener.LocalEndpoint.Port
    $job = Start-ThreadJob -ScriptBlock $serve -ArgumentList $listener,$case,$tray
    $timeout = if ($case.Slow -or $case.Silent) { 350 } else { 3000 }
    # A silent proxy: the PowerShell probe gives up after about 360 ms. The tray waits 350 ms for UDP ASSOCIATE, then
    # 350 ms for the unanswered HTTP probe, and its process needs time to start. Keep limits below the server's 3.5 s
    # hang-up so a missing timeout still fails, with enough headroom for a busy machine.
    $silentMin, $silentLimit = if ($tray) { 650, 2900 } else { 300, 2500 }
    $clock = [Diagnostics.Stopwatch]::StartNew()
    try {
        if ($tray) {
            $mode = if ($case.Connect) { 'connect' } elseif ($case.Reject) { 'reject' } elseif ($case.Shell) { 'shell' } else { 'local' }
            $result = & $TrayExe --socks $port $timeout $mode | ConvertFrom-Json
            if ($LASTEXITCODE) { throw 'Tray probe failed' }
        } else {
            $result = Test-XqSocks5Upstream -ProxyHost '127.0.0.1' -ProxyPort $port -TimeoutMs $timeout
        }
        if (-not $result.Socks5Tcp -or $result.UdpAssociate -ne [bool]$case.Relay -or
            (-not $tray -and $result.RelayEndpoint -ne $case.Relay) -or
            ($tray -and -not $case.Connect -and [bool]$result.HttpProxy -ne [bool]$case.Http) -or
            ($case.Silent -and ($clock.ElapsedMilliseconds -lt $silentMin -or $clock.ElapsedMilliseconds -gt $silentLimit)) -or
            # Nothing accepts a second connection here, so an HTTP probe would still be queued on the listener.
            ($case.Shell -and $listener.Pending())) {
            throw "Unexpected result for $($case.Name), tray=$tray, $($clock.ElapsedMilliseconds)ms : $($result | ConvertTo-Json -Compress)"
        }
        if (-not (Wait-Job $job -Timeout 5)) { throw "Server timeout for $($case.Name)" }
        Receive-Job $job -ErrorAction Stop
    } finally {
        $listener.Stop()
        Remove-Job $job -Force
    }
}

$v4 = [byte[]](5,0,0,1,127,0,0,1,12,0)
$v6 = [byte[]](@(5,0,0,4) + [Net.IPAddress]::IPv6Loopback.GetAddressBytes() + @(12,0))
$domain = 'long-name-of-the-relay.example.test'
foreach ($case in @(
    @{Name='IPv4'; Reply=$v4; Relay='127.0.0.1:3072'; Http=$true; Split=$true}
    @{Name='IPv6'; Reply=$v6; Relay='[::1]:3072'; Http=$true; Split=$true}
    @{Name='domain'; Reply=[byte[]](@(5,0,0,3,$domain.Length) + [Text.Encoding]::ASCII.GetBytes($domain) + @(12,0)); Relay="$($domain):3072"; Http=$true; Split=$true}
    @{Name='truncated IPv6'; Reply=[byte[]]$v6[0..9]}
    @{Name='unknown address type'; Reply=[byte[]](5,0,0,6,0,0,0,0,0,0); Http=$true}
    @{Name='slow response'; Reply=$v4; Slow=$true}
    # The proxy hangs up after UDP ASSOCIATE: the tray must still check the HTTP mixed port.
    @{Name='closed after UDP ASSOCIATE'; Reply=[byte[]]@(); Http=$true}
    # The proxy never answers UDP ASSOCIATE: both probes must give up at the deadline.
    @{Name='silent'; Reply=[byte[]]@(); Silent=$true}
)) {
    Test-SocksReply $case $false
    Test-SocksReply $case $true
}
Write-Output 'PASS PowerShell and tray split SOCKS5 replies, truncated IPv6, invalid address type, HTTP mixed port and handshake deadline'
Test-SocksReply @{Name='rejected CONNECT'; Reply=$v6; Relay='[::1]:3072'; Http=$true; Reject=$true} $true
Test-SocksReply @{Name='CONNECT'; Reply=[byte[]]($v6 + 42); Split=$true; Connect=$true} $true
# The tray checks the upstream on its UI thread before it opens a terminal: no HTTP probe there, whether or not
# UDP ASSOCIATE works.
Test-SocksReply @{Name='terminal probe'; Reply=$v4; Relay='127.0.0.1:3072'; Shell=$true} $true
Test-SocksReply @{Name='terminal probe, closed after UDP ASSOCIATE'; Reply=[byte[]]@(); Shell=$true} $true

$closedListener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, 0)
$closedListener.Start()
$closedPort = $closedListener.LocalEndpoint.Port
$closedListener.Stop()
$refused = Test-XqSocks5Upstream -ProxyHost '127.0.0.1' -ProxyPort $closedPort -TimeoutMs 1000
if ($refused.Reachable -or -not $refused.Error -or $refused.Error -match 'One or more errors|Wait') {
    throw "Unwrapped connection error expected, got: $($refused.Error)"
}
Write-Output 'PASS tray second authentication, complete SOCKS5 CONNECT before TLS, terminal probe without HTTP and clean refused error'
