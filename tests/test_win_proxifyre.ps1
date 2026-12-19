#requires -Version 7.3
# Run with: pwsh.exe -NoProfile -NonInteractive -File tests/test_win_proxifyre.ps1
$ErrorActionPreference = 'Stop'
$scripts = Join-Path (Split-Path -Parent $PSScriptRoot) 'WIKI\WIN_PROXIFYRE\scripts'
# Launch and status both discover controllers, including through routes.json.
$suiteEnv = @{}
foreach ($name in 'APPDATA','LOCALAPPDATA','ProgramFiles','XQ_WINTUN_ROUTES_FILE','XQ_WINTUN_MIHOMO_ENDPOINT','XQ_WINTUN_MIHOMO_SECRET','XQ_WINTUN_ACTIVE','XQ_TEST_VERIFY') {
    $suiteEnv[$name] = [Environment]::GetEnvironmentVariable($name)
}
$suiteDir = [IO.Directory]::CreateTempSubdirectory('xq-offline-').FullName
try {
$env:APPDATA = $suiteDir
$env:LOCALAPPDATA = Join-Path $suiteDir 'Local'
$env:ProgramFiles = Join-Path $suiteDir 'Program Files'
$env:XQ_WINTUN_ROUTES_FILE = Join-Path $suiteDir 'routes.json'
$env:XQ_WINTUN_MIHOMO_ENDPOINT = $null
$env:XQ_WINTUN_MIHOMO_SECRET = $null
$env:XQ_TEST_VERIFY = $null
# Load the commands without installing a prompt in an existing regional session.
$env:XQ_WINTUN_ACTIVE = $null
. (Join-Path $scripts 'xq_wintun.ps1')
# 真实 logman：不存在的会话返回 0x80300002。调用方把非零退出码当错误、或有同名局部变量时结果不变，全局 LASTEXITCODE 不变
& {
    $PSNativeCommandUseErrorActionPreference = $true
    $global:LASTEXITCODE = 77
    $LASTEXITCODE = 0
    $missingCode = Get-XqEtwSessionExitCode -Name ('xq-test-' + [guid]::NewGuid().ToString('N'))
    if ($missingCode -ne 0x80300002 -or $global:LASTEXITCODE -ne 77) {
        throw "不存在的 ETW 会话判断错误: code=$missingCode LASTEXITCODE=$global:LASTEXITCODE"
    }
}
# 其余测试不查真实会话，结果不取决于本机服务是否在运行。
function logman.exe { $global:LASTEXITCODE = 0 }
& (Join-Path $PSScriptRoot 'test_win_diag_update.ps1')
$launcher = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'xq-wintun\xq-tun-run.exe'
$trayCases = [System.Collections.Generic.List[object]]::new()

function Test-XqConfigCase([string]$Label, [bool]$Expected, [scriptblock]$Change, [switch]$Repair) {
    $rule = [ordered]@{
        enabled = $true
        includeChildren = $true
        appNames = @($launcher, 'C:\[Dev]\Other App.exe')
        socks5ProxyEndpoint = '127.0.0.1:3066'
        supportedProtocols = @('TCP','UDP')
        supportedAddressFamilies = @('IPv4')
    }
    $config = [ordered]@{bypassLan = $true; proxies = @($rule)}
    & $Change
    $json = ConvertTo-Json -InputObject $config -Depth 6 -Compress
    if ($Label -eq 'root array') { $json = "[$json]" }
    $ps = & {
        function Test-Path { param($LiteralPath) $LiteralPath -in @('config.json', $launcher) }
        function Get-Content { $json }
        Test-XqProxiFyreConfig -ConfigPath 'config.json' -LauncherPath $launcher
    }
    if ($ps.Valid -ne $Expected) { throw "PowerShell $Label expected $Expected, got $($ps.Valid) $($ps.Reason)" }
    $case = @{ Label=$Label; Json=$json; Valid=$Expected; Repair=[bool]$Repair }
    if ($Repair) { $case.OriginalApps = $rule.appNames }
    $trayCases.Add($case)
    Write-Output "PASS $Label"
}

& {
    Test-XqConfigCase 'valid' $true {}
    Test-XqConfigCase 'root array' $false {}
    Test-XqConfigCase 'empty proxies' $false { $config.proxies = @() }
    Test-XqConfigCase 'two rules' $false { $config.proxies += $rule }
    $slotLauncher1 = Join-Path (Split-Path -Parent $launcher) 'routes\xq-tun-run-17001.exe'
    $slotRule = {
        [ordered]@{
            id = 'xq-slot-17001'
            enabled = $true
            includeChildren = $true
            appNames = @($slotLauncher1)
            socks5ProxyEndpoint = '127.0.0.1:17001'
            supportedProtocols = @('TCP', 'UDP')
            supportedAddressFamilies = @('IPv4')
        }
    }
    Test-XqConfigCase 'valid multi rules' $true { $config.proxies += (& $slotRule) }
    Test-XqConfigCase 'second rule ipv6' $false { $s = & $slotRule; $s.supportedAddressFamilies = @('IPv4', 'IPv6'); $config.proxies += $s }
    Test-XqConfigCase 'second rule tcp only' $false { $s = & $slotRule; $s.supportedProtocols = @('TCP'); $config.proxies += $s }
    Test-XqConfigCase 'second rule no children' $false { $s = & $slotRule; $s.includeChildren = $false; $config.proxies += $s }
    Test-XqConfigCase 'second rule disabled' $false { $s = & $slotRule; $s.enabled = $false; $config.proxies += $s }
    Test-XqConfigCase 'wrong root key' $false { $config.Remove('bypassLan'); $config.BypassLan = $true }
    Test-XqConfigCase 'wrong required key' $false { $rule.Remove('includeChildren'); $rule.IncludeChildren = $true }
    Test-XqConfigCase 'wrong optional key' $false { $rule.Remove('enabled'); $rule.Enabled = $false }
    Test-XqConfigCase 'wrong protocols key' $false { $rule.Remove('supportedProtocols'); $rule.SupportedProtocols = @('TCP') }
    Test-XqConfigCase 'disabled' $false { $rule.enabled = $false }
    Test-XqConfigCase 'null enabled' $true { $rule.enabled = $null }
    Test-XqConfigCase 'missing enabled' $true { $rule.Remove('enabled') }
    Test-XqConfigCase 'null protocols' $false { $rule.supportedProtocols = $null }
    Test-XqConfigCase 'missing protocols' $true { $rule.Remove('supportedProtocols') }
    Test-XqConfigCase 'tcp only' $false { $rule.supportedProtocols = @('TCP') }
    Test-XqConfigCase 'dns endpoint' $true { $rule.socks5ProxyEndpoint = 'proxy.example:65535' }
    Test-XqConfigCase 'invalid host' $false { $rule.socks5ProxyEndpoint = 'example/path:3066' }
    Test-XqConfigCase 'invalid ipv4' $false { $rule.socks5ProxyEndpoint = '999.0.0.1:3066' }
    Test-XqConfigCase 'invalid port' $false { $rule.socks5ProxyEndpoint = '127.0.0.1:99999' }
    Test-XqConfigCase 'empty excludes' $true { $config.excludes = @() }
    Test-XqConfigCase 'string excludes' $false { $config.excludes = 'karing.exe' }
    Test-XqConfigCase 'wrong excludes key' $false { $config.Excludes = @('karing.exe') }
    Test-XqConfigCase 'null excludes' $false { $config.excludes = $null }
    Test-XqConfigCase 'blank exclude entry' $false { $config.excludes = @('karing.exe', ' ') }
    Test-XqConfigCase 'non-string exclude' $false { $config.excludes = @(42) }
    Test-XqConfigCase 'valid excludes' $true { $config.excludes = @('karing.exe', 'C:\[Dev]\App.exe') }
    Test-XqConfigCase 'malformed apps' $false { $rule.appNames = 'foo.exe' }
    Test-XqConfigCase 'invalid app entry' $false { $rule.appNames = @(1) }
    Test-XqConfigCase 'missing launcher' $false { $rule.appNames = @('C:\[Dev]\Other App.exe') } -Repair
    Test-XqConfigCase 'empty apps' $false { $rule.appNames = @() } -Repair
    Test-XqConfigCase 'missing apps' $false { $rule.Remove('appNames') } -Repair
}

& {
    $parserCases = @(
        @{ Raw = '{"ip":"203.0.113.9"}'; Expected = '203.0.113.9' }
        @{ Raw = '{"ip":"2001:0DB8:0:0:0:0:0:9"}'; Expected = '2001:db8::9' }
        @{ Raw = "2001:DB8::9`r`n"; Expected = '2001:db8::9' }
        @{ Raw = '1'; Expected = $null }
        @{ Raw = 'fe80::1%12'; Expected = $null }
        @{ Raw = 'not an address'; Expected = $null }
        @{ Raw = ''; Expected = $null }
    )
    foreach ($case in $parserCases) {
        $actual = Extract-XqIpFromProbeOutput -Raw $case.Raw
        if ($actual -cne $case.Expected) { throw "探测 IP 解析错误: $($case.Raw) => '$actual'" }
    }
    if ((Format-XqMaskedIp '2001:db8::9') -cne '2001:db8:* (IPv6)' -or
        (Format-XqMaskedIp '::1') -cne '::1' -or
        (Format-XqMaskedIp 'fe80::1%12') -cne 'fe80:0:* (IPv6)') {
        throw 'IPv6 出口脱敏错误'
    }
    Write-Output 'PASS IPv4/IPv6 探测解析、规范化比较、区域标识拒绝和脱敏'
}

& (Join-Path $PSScriptRoot 'test_win_install.ps1')

# Exercise C# compilation, service-only on/off semantics, regional shells and argument passing.
& {
    $svcState = [pscustomobject]@{ Status = 'Running' }
    $svcState | Add-Member -MemberType ScriptMethod -Name Refresh -Value {}
    $svcState | Add-Member -MemberType ScriptMethod -Name WaitForStatus -Value { param($target, $timeout) }
    $serviceEvents = [System.Collections.Generic.List[string]]::new()

    function Get-Service { $svcState }
    function Invoke-XqServiceControl {
        param([string]$Operation)
        $serviceEvents.Add($Operation)
        $svcState.Status = if ($Operation -eq 'Start') { 'Running' } else { 'Stopped' }
    }
    function Test-XqProxiFyreConfig { [pscustomobject]@{Valid=$true; Host='127.0.0.1'; Port=3066} }
    function Test-XqSocks5Upstream { [pscustomobject]@{Socks5Tcp=$true; UdpAssociate=$true} }
    function Start-XqTrayIfAvailable { $serviceEvents.Add('Tray') }
    function Get-XqSessionProcess {}

    $oldPath = $env:Path
    $savedEnv = @{}
    foreach ($name in 'XQ_WINTUN_ACTIVE','XQ_WINTUN_REGION','XQ_WINTUN_ROUTE','XQ_WINTUN_PORT','XQ_WINTUN_ROUTES_FILE','XQ_TEST_WINTUN_SCRIPT','TZ','LANG','LC_ALL','LC_CTYPE','HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY') {
        $savedEnv[$name] = [Environment]::GetEnvironmentVariable($name)
    }
    $temp = Join-Path ([IO.Path]::GetTempPath()) ('xq test ' + [guid]::NewGuid().ToString('N'))
    $bin = Join-Path $temp 'xq-wintun'
    $shim = Join-Path $bin 'xq-argv.cmd'
    $other = Join-Path $bin 'xq args & batch.bat'
    $exe = Join-Path $bin 'xq-tun-run.exe'
    $trayExe = Join-Path $bin 'tray-tests.exe'
    $casesFile = Join-Path $bin 'cases.json'
    $source = Join-Path $bin 'args.cs'
    $echoExe = Join-Path $bin 'args.exe'
    $resultPath = Join-Path $bin 'args.txt'
    $compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    $null = [IO.Directory]::CreateDirectory($bin)
    try {
        $env:Path = "$bin;$oldPath"
        $env:XQ_WINTUN_ROUTES_FILE = Join-Path $temp 'isolated-nonexistent-routes.json'
        $env:XQ_WINTUN_ROUTE = $null
        $env:XQ_WINTUN_PORT = $null
        $env:HTTP_PROXY = 'test-parent'
        $env:HTTPS_PROXY = ''
        $env:NO_PROXY = $null
        $env:TZ = 'UTC'
        # The runtime determines whether empty process variables are distinct from unset.
        $emptyProxy = [Environment]::GetEnvironmentVariable('HTTPS_PROXY')
        function Assert-XqParentEnv {
            if ($env:HTTP_PROXY -cne 'test-parent' -or $env:TZ -cne 'UTC' -or
                $null -ne $env:NO_PROXY -or $env:HTTPS_PROXY -cne $emptyProxy) {
                throw 'Parent proxy or timezone changed, including empty vs. unset'
            }
        }
        $echoCode = @'
using System.IO;
using System;
using System.Diagnostics;
class Args {
    // 用真实启动壳的 PID 区分各条透明路径。不同端口返回不同出口，串用启动壳就会失败。
    static int Verify(string[] args, string mode) {
        string options = string.Join("|", args, 0, args.Length - 1);
        const string common = "-q|-4|-sS|--max-time|6|--noproxy|";
        const string prefix = common + "|--proxy|socks5://";
        bool upstream = options.StartsWith(prefix);
        string url = args[args.Length - 1];
        bool fallback = url == "https://icanhazip.com/";
        if (!fallback && url != "https://api.country.is/") return 41;
        int port = 3066;
        if (upstream) {
            port = int.Parse(options.Substring(options.LastIndexOf(':') + 1));
        } else {
            if (options != common + "*" || Environment.GetEnvironmentVariable("XQ_WINTUN_ACTIVE") != "1") return 44;
            string root = Environment.GetEnvironmentVariable("XQ_WINTUN_ROOT_PID");
            if (root == "test-session") {
                if (Environment.GetEnvironmentVariable("XQ_WINTUN_ROUTE") != null)
                    port = int.Parse(Environment.GetEnvironmentVariable("XQ_WINTUN_PORT"));
            } else {
                if (mode == "session") return 45;
                using (var p = Process.GetProcessById(int.Parse(root))) {
                    if (p.ProcessName != "xq-tun-run")
                        port = int.Parse(p.ProcessName.Substring("xq-tun-run-".Length));
                }
            }
        }
        string dir = AppDomain.CurrentDomain.BaseDirectory;
        string phase = fallback ? "second" : "first";
        string key = phase + "-" + (upstream ? "proxy-" : "tun-") + port + ".probe";
        File.WriteAllText(Path.Combine(dir, key), options);
        if (mode == "parallel") {
            // 同轮 4 个目标的 8 个进程都已启动才允许退出，先后串行会超时。
            var timer = Stopwatch.StartNew();
            while (Directory.GetFiles(dir, phase + "-*.probe").Length < 8) {
                if (timer.ElapsedMilliseconds > 4000) return 46;
                System.Threading.Thread.Sleep(25);
            }
            if (!fallback) return 7;
        }
        if ((mode == "no-tun" && !upstream) || (mode == "no-proxy" && upstream) || mode == "dead") return 7;
        if ((mode == "fallback" || mode == "ipv6-fallback") && upstream && !fallback) { Console.WriteLine("invalid"); return 0; }
        bool ipv6 = mode.StartsWith("ipv6", StringComparison.Ordinal);
        string ip = ipv6 ? "2001:db8::1" : "203.0.113." + (port % 100);
        if (mode == "different" && !upstream) ip = "198.51.100.7";
        if (mode == "ipv6-mismatch" && !upstream) ip = "203.0.113.7";
        if (mode == "ipv6-compressed" && upstream) ip = "2001:0db8:0:0:0:0:0:1";
        if (mode == "ipv6-compressed" && !upstream) ip = "2001:db8::1";
        if (mode == "ipv6-fallback" && !upstream) ip = "2001:db8::1";
        string country = port == 17006 ? "GB" : "US";
        if (mode == "wrong") country = "SG";
        if (fallback) Console.WriteLine(ip);
        else Console.WriteLine("{\"ip\":\"" + ip + "\",\"country\":\"" + country + "\"}");
        return 0;
    }
    static int Main(string[] args) {
        if (args.Length > 0 && args[0] == "-q") {
            if (System.Environment.GetEnvironmentVariable("NO_PROXY") != null ||
                System.Environment.GetEnvironmentVariable("HTTP_PROXY") != null) return 43;
            string mode = Environment.GetEnvironmentVariable("XQ_TEST_VERIFY");
            if (!string.IsNullOrEmpty(mode)) return Verify(args, mode);
            string options = string.Join("|", args, 0, args.Length - 1);
            bool upstream = options == "-q|-4|-sS|--max-time|6|--noproxy||--proxy|socks5://127.0.0.1:3066";
            if (!upstream && options != "-q|-4|-sS|--max-time|6|--noproxy|*") return 44;
            bool current = System.Environment.GetEnvironmentVariable("XQ_WINTUN_ROOT_PID") == "test-session";
            System.Console.WriteLine(current && !upstream ? "198.51.100.7" : "203.0.113.42");
            return 0;
        }
        if (args.Length > 0 && args[0] == "--check-noenv") {
            foreach (string name in new[] { "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "TZ" })
                if (System.Environment.GetEnvironmentVariable(name) != null) return 42;
        }
        File.WriteAllLines(Path.Combine(System.AppDomain.CurrentDomain.BaseDirectory, "args.txt"), args);
        return 17;
    }
}
'@
        [IO.File]::WriteAllText($source, $echoCode)
        foreach ($file in $shim, $other) {
            [IO.File]::WriteAllText($file, '@"%~dp0args.exe" %*' + [Environment]::NewLine)
        }
        & $compiler /nologo /warn:4 /target:exe /out:$exe (Join-Path $scripts 'xq-tun-run.cs')
        if ($LASTEXITCODE) { throw 'Launcher compilation failed' }
        # The launcher has no default shell; without a program it must refuse instead of starting one.
        & $exe 2>$null
        if ($LASTEXITCODE -ne 2) { throw "Launcher without a program returned $LASTEXITCODE" }
        & $exe '--' 2>$null
        if ($LASTEXITCODE -ne 2) { throw "Launcher with only -- returned $LASTEXITCODE" }
        # Use the Framework compiler for System.Web.Extensions. Never run the tray's UI entry point.
        & $compiler /nologo /warn:4 /target:exe /main:TrayTests `
            /r:System.dll /r:System.Core.dll /r:System.Drawing.dll /r:System.Windows.Forms.dll /r:System.ServiceProcess.dll /r:System.Web.Extensions.dll `
            /out:$trayExe (Join-Path $scripts 'xq-tun-tray.cs') (Join-Path $PSScriptRoot 'test_win_tray.cs')
        if ($LASTEXITCODE) { throw 'Tray compilation failed' }
        [IO.File]::WriteAllText($casesFile, (ConvertTo-Json -InputObject $trayCases -Compress))
        & $trayExe $casesFile (Join-Path $scripts 'xq_wintun.ps1')
        if ($LASTEXITCODE) { throw 'Tray behavior tests failed' }
        & (Join-Path $PSScriptRoot 'test_win_socks.ps1') -TrayExe $trayExe
        & $compiler /nologo /warn:4 /target:exe /out:$echoExe $source
        if ($LASTEXITCODE) { throw 'Argument helper compilation failed' }
        Write-Output 'PASS C# launcher and tray compilation'

        # Redirect just the launcher without changing the Windows profile or cache path.
        $testLauncher = $exe
        function Join-Path {
            param($Path, $ChildPath)
            if ($ChildPath -eq 'xq-wintun\xq-tun-run.exe') { return $testLauncher }
            Microsoft.PowerShell.Management\Join-Path -Path $Path -ChildPath $ChildPath
        }

        # Exercise native argv, environment restoration and launcher inheritance without contacting an IP service.
        & {
            function Resolve-XqWinTunApplication($Name) {
                $expected = Join-Path $env:SystemRoot 'System32\curl.exe'
                if (-not [IO.File]::Exists($expected)) { $expected = 'curl.exe' }
                if ($Name -ne $expected) { throw "Unexpected probe program: $Name" }
                $echoExe
            }
            $savedRoot = $env:XQ_WINTUN_ROOT_PID
            $PSNativeCommandArgumentPassing = 'Legacy'
            try {
                $env:XQ_WINTUN_ROOT_PID = 'test-session'
                $env:NO_PROXY = '*'
                $newTree = Test-XqEndToEndProtection -LauncherPath $exe -ProxyHost 127.0.0.1 -ProxyPort 3066
                $oldTree = Test-XqEndToEndProtection -ProxyHost 127.0.0.1 -ProxyPort 3066
                if (!$newTree.Passed -or $newTree.Summary -notmatch '新启动壳' -or $oldTree.Passed -or
                    $oldTree.Summary -notmatch '当前会话新子进程.*198\.51\.\*\.\*.*203\.0\.\*\.\*' -or
                    $env:NO_PROXY -cne '*' -or $env:XQ_WINTUN_ROOT_PID -cne 'test-session') {
                    throw "Wrong probe argv, environment or parent: new=$($newTree.Summary) old=$($oldTree.Summary)"
                }
            } finally {
                $env:XQ_WINTUN_ROOT_PID = $savedRoot
                $env:NO_PROXY = $null
            }
            Assert-XqParentEnv
            Write-Output 'PASS native verification distinguishes current and new trees with NO_PROXY=*'
        }

        & {
            # 所有入口都限定到本次编译的程序和临时文件。服务与握手只用替身。
            $verifySaved = @{}
            foreach ($name in 'XQ_TEST_VERIFY','XQ_WINTUN_ROUTES_FILE','XQ_WINTUN_ACTIVE','XQ_WINTUN_PORT','XQ_WINTUN_ROUTE','XQ_WINTUN_ROOT_PID','NO_PROXY') {
                $verifySaved[$name] = [Environment]::GetEnvironmentVariable($name)
            }
            $slotDir = Join-Path $bin 'routes'
            $null = [IO.Directory]::CreateDirectory($slotDir)
            $verifyRules = @([pscustomobject]@{ Port=3066; Host='127.0.0.1'; AppNames=@($exe) })
            foreach ($port in 17006,17001,16880) {
                $slotPath = Join-Path $slotDir "xq-tun-run-$port.exe"
                [IO.File]::Copy($exe, $slotPath)
                $verifyRules += [pscustomobject]@{
                    Port=$port; Host=if ($port -eq 17001) { '127.0.0.2' } else { '127.0.0.1' }
                    AppNames=@($slotPath)
                }
            }
            $verifySvc = [pscustomobject]@{ Status='Running' }
            $started = [datetime]::UtcNow
            $verifyPf = [pscustomobject]@{
                Valid=$true; Host='127.0.0.1'; Port=3066; Rules=$verifyRules; ConfigWriteUtc=$started
            }
            $validConfig = $verifyPf
            function Get-Service { $verifySvc }
            function Get-XqServiceStartUtc { $started }
            function Test-XqProxiFyreConfig { $verifyPf }
            function Test-XqSocks5Upstream($ProxyHost, $ProxyPort) {
                [pscustomobject]@{
                    Socks5Tcp=$true; UdpAssociate=($env:XQ_TEST_VERIFY -ne 'no-udp')
                    Error='UDP ASSOCIATE'
                }
            }
            function Resolve-XqWinTunApplication { $echoExe }
            function Invoke-XqServiceControl { throw '自检不能操作服务' }
            function Start-XqTrayIfAvailable { throw '自检不能启动托盘' }
            function Invoke-TestVerify([string]$Mode, [int]$Code, [string[]]$Targets = @()) {
                foreach ($file in [IO.Directory]::GetFiles($bin, '*.probe')) { [IO.File]::Delete($file) }
                $env:XQ_TEST_VERIFY = $Mode
                $global:LASTEXITCODE = 77
                $lines = @(xq_wintun route verify @Targets -Json *>&1)
                if ($global:LASTEXITCODE -ne $Code -or $lines.Count -ne 1 -or $lines[0] -isnot [string] -or
                    $lines[0] -match '[^\x20-\x7e]') {
                    throw "自检输出或退出码错误，场景 $Mode，退出码 $global:LASTEXITCODE，输出 $lines"
                }
                $doc = $lines[0] | ConvertFrom-Json
                if ($doc.version -ne 2 -or ($Mode -ne 'error' -and
                    ($doc.targets -isnot [array] -or !$doc.targets.Count -or $doc.error -or
                     $doc.inSession -isnot [bool] -or $doc.service -ne $verifySvc.Status))) {
                    throw "自检 JSON 格式异常 $lines"
                }
                $doc
            }
            try {
                $env:NO_PROXY = '*'
                $env:XQ_WINTUN_ROUTES_FILE = Join-Path $temp 'verify.json'
                $mainOnly = Invoke-TestVerify ok 0
                if ($mainOnly.targets.Count -ne 1 -or $mainOnly.targets[0].name -cne 'main') {
                    throw '没有 routes.json 时应仅检查主出口'
                }
                [IO.File]::WriteAllText($env:XQ_WINTUN_ROUTES_FILE, @'
{"routes":[{"name":"london","port":17006,"region":"UK","group":"英国出口"},
           {"name":"east","port":17001,"region":"US","group":"美国出口"},
           {"name":"local","port":16880,"mode":"direct"}]}
'@)
                $all = Invoke-TestVerify ok 0
                $main,$uk,$us,$direct = $all.targets
                if ($all.inSession -or ($all.targets.name -join ',') -cne 'main,london,east,local' -or
                    ($all.targets | Where-Object { $_.result -cne 'PASS' -or $_.endToEnd -cne 'PASS' -or
                        $_.upstream -cne 'PASS' -or !$_.upstreamIp -or $_.tunIp -cne $_.upstreamIp }) -or
                    $main.countryCheck -cne 'SKIP' -or $direct.countryCheck -cne 'SKIP' -or
                    $uk.region -cne 'UK' -or $uk.expectedCountry -cne 'GB' -or $uk.country -cne 'GB' -or
                    $uk.countryCheck -cne 'PASS' -or $us.countryCheck -cne 'PASS' -or
                    $us.upstreamIp -cne '203.0.113.1' -or $us.host -cne '127.0.0.2' -or $us.port -ne 17001 -or
                    [IO.File]::ReadAllText((Join-Path $bin 'first-proxy-17001.probe')) -notlike '*socks5://127.0.0.2:17001' -or
                    [IO.Directory]::GetFiles($bin, '*.probe').Count -ne 8) {
                    throw "各出口自检结果异常 $($all | ConvertTo-Json -Depth 4)"
                }
                $table = xq_wintun route verify east 6>&1 | Out-String -Width 300
                if ($table -notmatch '203\.0\.\*\.\*' -or $table -match '203\.0\.113\.1' -or $table -notmatch 'PASS') {
                    throw "自检表格未显示脱敏出口及状态 $table"
                }
                $selection = Invoke-TestVerify ok 0 @('EAST','17006','main')
                if ($selection.targets.Count -ne 3 -or ($selection.targets.name -join ',') -cne 'east,london,main') {
                    throw '按别名、端口、主出口选择自检目标失败'
                }
                # 上游不可用时连接直接失败、不回落直连，只算 WARN。透明路径在上游失效时仍能上网则是泄漏，算 FAIL。
                foreach ($mode in 'different','no-tun','no-proxy','wrong','dead','no-udp') {
                    $leak = $mode -in 'different','no-tun','no-proxy'
                    $down = $mode -in 'dead','no-udp'
                    $r = (Invoke-TestVerify $mode $(if ($down) { 0 } else { 1 }) east).targets[0]
                    if ($r.result -cne $(if ($down) { 'WARN' } else { 'FAIL' }) -or !$r.note) { throw "自检 $mode 未报告失败原因" }
                    if ($leak -and ($r.endToEnd -cne 'FAIL' -or $r.note -notmatch 'ETW')) {
                        throw "透明路径故障缺少诊断提示 $mode"
                    }
                    if ($mode -eq 'wrong' -and ($r.endToEnd -cne 'PASS' -or $r.countryCheck -cne 'FAIL' -or $r.note -notmatch 'route set east')) {
                        throw '实际出口国家不符时应提示切换节点'
                    }
                    if ($mode -in 'no-proxy','dead','no-udp' -and $r.upstream -cne 'FAIL') {
                        throw "上游失败时应标记上游 $mode"
                    }
                    if ($down -and ($r.endToEnd -cne 'SKIP' -or $r.note -notmatch '不会回落直连|跳过端到端比对')) {
                        throw "上游失效且透明路径不通时应跳过比对 $mode"
                    }
                    if ($mode -eq 'no-udp' -and [IO.Directory]::GetFiles($bin, '*.probe').Count) {
                        throw '握手失败时不应发起公网探测'
                    }
                }
                $r = (Invoke-TestVerify fallback 0 east).targets[0]
                if ($r.endToEnd -cne 'PASS' -or $r.countryCheck -cne 'UNKNOWN' -or $r.country -or
                    [IO.Directory]::GetFiles($bin, 'second-*.probe').Count -ne 1) {
                    throw '仅失败的上游应回退到无国家信息的备用接口'
                }
                $r = (Invoke-TestVerify ipv6 0 east).targets[0]
                if ($r.result -cne 'PASS' -or $r.endToEnd -cne 'PASS' -or $r.countryCheck -cne 'PASS' -or
                    $r.upstreamIp -cne '2001:db8::1' -or $r.tunIp -cne '2001:db8::1') {
                    throw "IPv6 双路径自检应通过并校验国家: $($r | ConvertTo-Json)"
                }
                $r = (Invoke-TestVerify ipv6-mismatch 1 east).targets[0]
                if ($r.result -cne 'FAIL' -or $r.endToEnd -cne 'FAIL' -or
                    $r.note -notmatch 'IPv6.*IPv4|IPv4.*IPv6' -or $r.note -notmatch '未经过上游') {
                    throw "IPv6/IPv4 地址族不一致时应失败并说明透明路径未经过上游: $($r | ConvertTo-Json)"
                }
                $r = (Invoke-TestVerify ipv6-fallback 0 east).targets[0]
                if ($r.result -cne 'PASS' -or $r.countryCheck -cne 'UNKNOWN' -or $r.country -or
                    $r.upstreamIp -cne '2001:db8::1') {
                    throw "IPv6 备用接口应保留出口并将国家标为 UNKNOWN: $($r | ConvertTo-Json)"
                }
                $r = (Invoke-TestVerify ipv6-compressed 0 east).targets[0]
                if ($r.result -cne 'PASS' -or $r.endToEnd -cne 'PASS' -or
                    $r.upstreamIp -cne '2001:db8::1' -or $r.tunIp -cne '2001:db8::1') {
                    throw "IPv6 完整与压缩形式应 canonical 后相等: $($r | ConvertTo-Json)"
                }
                $parallel = Invoke-TestVerify parallel 0
                if (($parallel.targets | Where-Object endToEnd -ne 'PASS') -or
                    [IO.Directory]::GetFiles($bin, '*.probe').Count -ne 16) {
                    throw '两轮探测均应并发运行'
                }
                $usExe = $verifyRules[2].AppNames[0]
                foreach ($case in 'stopped','stale','invalid','unsynced','missing') {
                    switch ($case) {
                        'stopped' { $verifySvc.Status = 'Stopped' }
                        'stale' { $verifyPf.ConfigWriteUtc = $started.AddMinutes(1) }
                        'invalid' { $verifyPf = [pscustomobject]@{ Valid=$false; Reason='无效配置' } }
                        'unsynced' { $verifyRules[2].AppNames = @('other.exe') }
                        'missing' { [IO.File]::Delete($usExe) }
                    }
                    $r = (Invoke-TestVerify ok 0 east).targets[0]
                    if ($r.endToEnd -cne 'SKIP' -or $r.countryCheck -cne 'PASS' -or !$r.note -or
                        [IO.Directory]::GetFiles($bin, '*-tun-*.probe').Count -or
                        ($case -in 'unsynced','missing' -and $r.note -notmatch 'sync-pf')) {
                        throw "跳过端到端时应说明原因并照常检查国家 $case $($r | ConvertTo-Json)"
                    }
                    $verifySvc.Status = 'Running'
                    $verifyPf = $validConfig
                    $verifyPf.ConfigWriteUtc = $started
                    $verifyRules[2].AppNames = @($usExe)
                    if ($case -eq 'missing') { [IO.File]::Copy($exe, $usExe) }
                }
                $env:XQ_WINTUN_ACTIVE = '1'
                $env:XQ_WINTUN_ROOT_PID = 'test-session'
                foreach ($alias in 'east','main') {
                    $env:XQ_WINTUN_ROUTE = if ($alias -eq 'east') { '旧别名' } else { $null }
                    $env:XQ_WINTUN_PORT = if ($alias -eq 'east') { '17001' } else { '3066' }
                    $inside = Invoke-TestVerify session 0
                    if (!$inside.inSession -or ($inside.targets | Where-Object endToEnd -eq 'PASS').name -cne $alias -or
                        @($inside.targets | Where-Object { $_.endToEnd -ceq 'SKIP' -and $_.note -match '托盘|普通终端' }).Count -ne 3 -or
                        $inside.targets[1].countryCheck -cne 'PASS' -or [IO.Directory]::GetFiles($bin, '*.probe').Count -ne 5) {
                        throw "会话内只能检查本树的透明路径 $alias"
                    }
                }
                # 会话内的当前出口不经启动壳，规则缺失时也要实测，泄漏才会显示为 FAIL。
                $env:XQ_WINTUN_ROUTE = '旧别名'
                $env:XQ_WINTUN_PORT = '17001'
                $verifyRules[2].AppNames = @('other.exe')
                $r = (Invoke-TestVerify session 0 east).targets[0]
                $verifyRules[2].AppNames = @($usExe)
                if ($r.endToEnd -cne 'PASS' -or $r.note -notmatch 'sync-pf' -or
                    -not [IO.File]::Exists((Join-Path $bin 'first-tun-17001.probe'))) {
                    throw "会话内当前出口在槽位未同步时应照常比对并提示同步 $($r | ConvertTo-Json)"
                }
                $bad = Invoke-TestVerify error 1 @('east','不存在')
                if (!$bad.error -or [IO.Directory]::GetFiles($bin, '*.probe').Count) { throw '未知目标应在探测前报告 JSON 错误' }
                [IO.File]::WriteAllText($env:XQ_WINTUN_ROUTES_FILE, '{')
                if (!(Invoke-TestVerify error 1).error) { throw '路由配置损坏时应返回单行 JSON 错误' }
            } finally {
                foreach ($name in $verifySaved.Keys) {
                    [Environment]::SetEnvironmentVariable($name, ($verifySaved[$name] ?? [NullString]::Value))
                }
            }
            Assert-XqParentEnv
            Write-Output 'PASS route verify 离线双轮并发、逐目标出口与国家、会话限制、跳过条件、脱敏和单行 JSON'
        }

        & {
            $testLauncher = 'Invoke-XqTestProgram'
            function Invoke-XqTestProgram { $args[1] }
            if ((xq_wintun run args.exe) -ine $echoExe) { throw 'Bare exe was not resolved to the PATH application' }
            $literalDir = Join-Path $bin '[Dev] Test'
            $null = [IO.Directory]::CreateDirectory($literalDir)
            $literalExe = Join-Path $literalDir 'demo.exe'
            [IO.File]::Copy($echoExe, $literalExe)
            $dottedExe = Join-Path $bin 'app.v1.exe'
            [IO.File]::Copy($echoExe, $dottedExe)
            Push-Location -LiteralPath $bin
            try {
                if ((xq_wintun run $literalExe) -ine $literalExe -or
                    (xq_wintun run './[Dev] Test/demo') -ine $literalExe) { throw 'Literal or extensionless path failed' }
                if ((Resolve-XqWinTunApplication '.\app.v1') -ine $dottedExe) { throw 'Dotted application name failed' }
                $fs = Get-PSProvider FileSystem
                $savedHome = $fs.Home
                Push-Location Env:\
                try {
                    $fs.Home = $literalDir
                    if ((Resolve-XqWinTunApplication '.\[Dev] Test\demo.exe') -ine $literalExe) { throw 'Relative file from Env: failed' }
                    if ((Resolve-XqWinTunApplication '~\demo') -ine $literalExe) { throw 'Home path from Env: failed' }
                    if ((Resolve-XqWinTunApplication $literalExe.Substring(2)) -ine $literalExe) { throw 'Rooted path from Env: failed' }
                    foreach ($missingPath in "Env:$literalExe", 'XqMissingDrive:\app.exe', 'foo:bar') {
                        $message = ''
                        try { Resolve-XqWinTunApplication $missingPath } catch { $message = $_.Exception.Message }
                        if (!$message.StartsWith("找不到可执行程序 '$missingPath'")) { throw "Unexpected path error for $missingPath ($message)" }
                    }
                } finally {
                    $fs.Home = $savedHome
                    Pop-Location
                }
            } finally { Pop-Location }
            $message = ''
            try { Resolve-XqWinTunApplication '' } catch { $message = $_.Exception.Message }
            if ($message -notmatch '程序名不能为空') { throw "Empty program name: $message" }
            Write-Output 'PASS literal brackets, extensionless paths and non-filesystem current location'
            function Start-Process {
                [CmdletBinding()]
                param($FilePath, $ArgumentList, $WindowStyle, [switch]$PassThru)
                if ($PSBoundParameters['ErrorAction'] -ne 'Stop' -or $ArgumentList -cne ('-- "' + $echoExe + '"')) {
                    throw "Invalid background launcher arguments: $ArgumentList"
                }
                throw 'test-launch-failure'
            }
            $startFail = xq_wintun start args.exe 6>&1 | Out-String
            if ($startFail -notmatch '\[X\].*test-launch-failure' -or $startFail -match '\[OK\]') {
                throw "Background launcher failure was not reported: $startFail"
            }
            foreach ($mode in 'run','start') {
                $missing = xq_wintun $mode (Join-Path $bin 'missing.exe') 6>&1 | Out-String
                if ($missing -notmatch '\[X\].*找不到可执行程序' -or $missing -match '\[OK\]') {
                    throw "Missing program was passed to launcher for $mode ($missing)"
                }
            }
            Write-Output 'PASS run/start resolve exe paths and report missing targets and launcher failures'
        }

        # A refusal must precede both launching a session and attempting to control the service.
        & {
            function Get-Service($Name) {
                if ($Name -ne 'ProxiFyreService') { throw "Unexpected service: $Name" }
                if ($refusal -ne 'Missing') { $svcState }
            }
            function Test-XqProxiFyreConfig {
                [pscustomobject]@{ Valid = $refusal -ne 'Invalid'; Reason = 'bad config'; Host = '127.0.0.1'; Port = 3066 }
            }
            function Test-XqSocks5Upstream($ProxyHost, $ProxyPort) {
                if ($ProxyHost -ne '127.0.0.1' -or $ProxyPort -ne 3066 -or $refusal -notin 'TCP','UDP ASSOCIATE','Tracking') {
                    throw "Unexpected probe of $($ProxyHost):$ProxyPort for $refusal"
                }
                # Fail each check independently so ignoring either one is observable.
                [pscustomobject]@{ Socks5Tcp = $refusal -ne 'TCP'; UdpAssociate = $refusal -ne 'UDP ASSOCIATE'; Error = $refusal }
            }
            function Enter-XqWinTunSubShell { $serviceEvents.Add('Shell') }
            function Invoke-XqWinTunProcess { $serviceEvents.Add('Program') }
            # 会话可能在准备期间才消失，所以必须在探测上游和启动托盘之后检查。
            function logman.exe {
                if ($null -eq $trackingCode) { throw 'logman 不可用' }
                $global:LASTEXITCODE = if ($serviceEvents.Contains('Tray')) { $trackingCode } else { 0 }
            }
            function Start-Sleep {}
            foreach ($verb in 'on','shell','run','start') {
                $cmdArgs = @($verb)
                if ($verb -in 'run','start') { $cmdArgs += 'args.exe' }
                foreach ($refusal in 'Missing','Stopped','StartPending','Invalid','Tracking','TCP','UDP ASSOCIATE') {
                    $svcState.Status = if ($verb -eq 'on') { 'Stopped' } else { 'Running' }
                    $trackingCode = if ($refusal -eq 'Tracking') { 0x80300002 } else { 0 }
                    if ($refusal -in 'Missing','Stopped','StartPending') {
                        if ($verb -eq 'on') { continue }
                        $svcState.Status = $refusal
                        $expected = 'ProxiFyreService 当前未运行，拒绝启动'
                    } elseif ($refusal -eq 'Tracking') {
                        # on 先启动服务再检查跟踪，在下面单独测试
                        if ($verb -eq 'on') { continue }
                        $expected = '子进程跟踪已中断，新的 [TUN] 子进程会直连，拒绝启动。请执行 xq_wintun off 后再 xq_wintun on，并重开 [TUN] 窗口'
                    } elseif ($refusal -eq 'Invalid') {
                        $expected = if ($verb -eq 'on') { '配置校验未通过，拒绝开启: bad config' } else { '配置校验失败，拒绝启动: bad config' }
                    } else {
                        $expected = if ($verb -eq 'on') { "上游 127.0.0.1:3066 不可用 ($refusal)，拒绝开启" } else { "上游 127.0.0.1:3066 握手失败 ($refusal)，拒绝启动" }
                    }
                    $serviceEvents.Clear()
                    $global:LASTEXITCODE = 0
                    $log = xq_wintun @cmdArgs 6>&1 | Out-String
                    $prepared = if ($refusal -eq 'Tracking') { 'Tray' } else { '' }
                    if (-not $log.Contains("[X] $expected") -or $log.Contains('[OK]') -or ($serviceEvents -join ',') -ne $prepared) {
                        throw "Expected $verb refusal for $refusal, events=$($serviceEvents -join ',') log=$log"
                    }
                    if ($verb -eq 'run' -and $LASTEXITCODE -eq 0) {
                        throw "Expected nonzero LASTEXITCODE when run is refused for $refusal"
                    }
                }
            }
            & {
                function Test-XqSocks5Upstream { [pscustomobject]@{ Socks5Tcp = $true; UdpAssociate = $true } }
                $refusal = ''
                $svcState.Status = 'Running'
                $savedError = [Console]::Error
                # 提醒写到标准错误，不能混进 run 的标准输出
                foreach ($case in @(@{ Code = 0; Warn = $false }, @{ Code = 0x80070005; Warn = $false }, @{ Code = 0x80071068; Warn = $true }, @{ Code = $null; Warn = $true })) {
                    $trackingCode = $case.Code
                    foreach ($verb in 'shell','run','start') {
                        $cmdArgs = @($verb)
                        if ($verb -ne 'shell') { $cmdArgs += 'args.exe' }
                        $serviceEvents.Clear()
                        $stderr = [IO.StringWriter]::new()
                        [Console]::SetError($stderr)
                        try { $log = xq_wintun @cmdArgs 6>&1 | Out-String } finally { [Console]::SetError($savedError) }
                        $launched = if ($verb -eq 'shell') { 'Tray,Shell' } else { 'Tray,Program' }
                        if (($serviceEvents -join ',') -ne $launched -or $log -match '\[X\]|无法确认' -or
                            $stderr.ToString().Contains('[!] 无法确认子进程跟踪是否正常') -ne $case.Warn) {
                            throw "跟踪查询返回 $($case.Code) 时 $verb 应照常启动: events=$($serviceEvents -join ',') log=$log stderr=$stderr"
                        }
                    }
                }
                # 在 [TUN] 窗口内或调用方重定义了 Write-Host 时，中断后同样不能启动
                function logman.exe { $global:LASTEXITCODE = 0x80300002 }
                $savedActive = $env:XQ_WINTUN_ACTIVE
                try {
                    $env:XQ_WINTUN_ACTIVE = '1'
                    foreach ($cmdArgs in @('shell','-NoEnv'), @('run','args.exe'), @('start','args.exe')) {
                        $serviceEvents.Clear()
                        $log = xq_wintun @cmdArgs 6>&1 | Out-String
                        if (-not $log.Contains('[X] 子进程跟踪已中断') -or $log.Contains('[OK]') -or ($serviceEvents -join ',') -notin '', 'Tray') {
                            throw "会话内跟踪中断时 $($cmdArgs -join ' ') 应拒绝启动: events=$($serviceEvents -join ',') log=$log"
                        }
                    }
                    $env:XQ_WINTUN_ACTIVE = $null
                    function Write-Host { param($Object, $ForegroundColor) Write-Output $Object }
                    foreach ($cmdArgs in @('shell', '-NoEnv'), @('run','args.exe'), @('start','args.exe')) {
                        $serviceEvents.Clear()
                        $null = xq_wintun @cmdArgs
                        if (($serviceEvents -join ',') -ne 'Tray') { throw "重定义 Write-Host 后 $($cmdArgs -join ' ') 仍启动了程序" }
                    }
                } finally { $env:XQ_WINTUN_ACTIVE = $savedActive }
            }
            Write-Output 'PASS launch and service gates for missing/inactive service, bad config, lost child tracking, TCP and UDP ASSOCIATE failures'
        }

        # Verify on/off strictly control the background service without entering or exiting shells.
        & {
            $testLauncher = 'Invoke-XqUnexpectedShell'
            function Invoke-XqUnexpectedShell { throw 'Service control must not launch a shell' }
            $savedActive = $env:XQ_WINTUN_ACTIVE
            try {
                $env:XQ_WINTUN_ACTIVE = $null
                $svcState.Status = 'Stopped'
                $serviceEvents.Clear()
                $onLog = xq_wintun on 6>&1 | Out-String
                if (($serviceEvents -join ',') -ne 'Start,Tray' -or $onLog -notmatch '\[OK\]') {
                    throw "Unexpected xq_wintun on behavior: events=$($serviceEvents -join ',') log=$onLog"
                }
                # 服务已启动但跟踪没有建立时，不能报告 [OK]
                & {
                    function logman.exe { $global:LASTEXITCODE = 0x80300002 }
                    function Start-Sleep {}
                    foreach ($before in 'Stopped','Running') {
                        $svcState.Status = $before
                        $serviceEvents.Clear()
                        $lostLog = xq_wintun on 6>&1 | Out-String
                        $wantEvents = if ($before -eq 'Stopped') { 'Start,Tray' } else { 'Tray' }
                        if (($serviceEvents -join ',') -ne $wantEvents -or $lostLog -notmatch '\[X\] 子进程跟踪已中断' -or
                            $lostLog -notmatch 'ProxiFyre\\logs' -or $lostLog -match '\[OK\]') {
                            throw "on 未报告跟踪中断: before=$before events=$($serviceEvents -join ',') log=$lostLog"
                        }
                    }
                }

                $env:XQ_WINTUN_ACTIVE = '1'
                $serviceEvents.Clear()
                $offLog = xq_wintun off 6>&1 | Out-String
                if (($serviceEvents -join ',') -ne 'Stop' -or $offLog -notmatch 'exit' -or
                    $offLog -notmatch '显式代理' -or $offLog -match '已回退直连' -or $env:HTTP_PROXY -ne 'test-parent') {
                    throw "Unexpected xq_wintun off behavior inside session: events=$($serviceEvents -join ',') log=$offLog"
                }

                foreach ($bad in @(@('on','-ServiceOnly'), @('on','-US'), @('off','-KeepShell'), @('status','-foo'), @('shell','-bad'))) {
                    $errLog = xq_wintun @bad 6>&1 | Out-String
                    if ($errLog -notmatch '\[X\]') { throw "Accepted invalid args: $($bad -join ' ')" }
                }
                Write-Output 'PASS service-only on/off and strict option validation'
            } finally {
                $svcState.Status = 'Running'
                $env:XQ_WINTUN_ACTIVE = $savedActive
            }
        }

        # Exercise interactive regional shells, nested pwsh culture inheritance and prompt tags.
        & {
            # Pass the path as data even to the nested pwsh.
            $env:XQ_TEST_WINTUN_SCRIPT = Join-Path $bin "xq ' $([char]0x2019) test.ps1"
            Copy-Item -LiteralPath (Join-Path $scripts 'xq_wintun.ps1') -Destination $env:XQ_TEST_WINTUN_SCRIPT
            $testLauncher = 'Invoke-XqTestShell'
            function Invoke-XqTestShell {
                if ($args[0] -ne '--') { throw 'Missing launcher separator' }
                $shell = $args[1]
                $options = $args[2..($args.Count - 1)]
                if (($options -join ' ') -match "`r|`n") { throw 'Multiline script leaked into command line' }
                $probe = @(
                    '"RESULT|" + (@($env:XQ_WINTUN_ACTIVE,$env:XQ_WINTUN_REGION,$env:TZ,$env:HTTP_PROXY,$env:LANG,$env:LC_ALL,$env:LC_CTYPE,(Get-Culture).Name,(Get-UICulture).Name) -join "|")',
                    'function global:Get-Service { [pscustomobject]@{Status="Running"} }; function global:prompt { "P>" }; . $env:XQ_TEST_WINTUN_SCRIPT; "PROMPT|" + (prompt)',
                    '& "$PSHOME\pwsh.exe" -NoLogo -NoProfile -Command ''. $env:XQ_TEST_WINTUN_SCRIPT; "CHILD|" + (Get-Culture).Name + "|" + (Get-UICulture).Name''',
                    'exit'
                )
                $probe | & $exe '--' $shell -NoProfile @options
                if ($LASTEXITCODE) { throw "Shell exited with $LASTEXITCODE" }
            }
            $savedActive = $env:XQ_WINTUN_ACTIVE
            $savedRegion = $env:XQ_WINTUN_REGION
            $parent = @($env:LANG,$env:LC_ALL,$env:LC_CTYPE,(Get-Culture).Name,(Get-UICulture).Name) -join '|'
            try {
                $env:XQ_WINTUN_ACTIVE = $null
                $env:XQ_WINTUN_REGION = $null
                & {
                    $testLauncher = 'Invoke-XqTestExit'
                    function Invoke-XqTestExit { $global:LASTEXITCODE = $testExitCode }
                    foreach ($testExitCode in 17, 126, 127) {
                        $log = xq_wintun shell -NoEnv 6>&1 | Out-String
                        if ($script:XqTrayShellCompleted -ne ($testExitCode -eq 17) -or
                            ($testExitCode -ne 17 -and ($log -notmatch "\[X\].*$testExitCode.*pwsh\.exe.*子会话" -or $log -match '子会话已结束'))) {
                            throw "Unexpected shell completion for exit code $testExitCode ($log)"
                        }
                        Assert-XqParentEnv
                    }
                    function Invoke-XqMissingLauncher {}
                    $testLauncher = 'Invoke-XqMissingLauncher'
                    $global:LASTEXITCODE = 5
                    $log = xq_wintun shell -NoEnv 6>&1 | Out-String
                    if ($script:XqTrayShellCompleted -or $log -notmatch '\[X\].*126.*pwsh\.exe' -or $log -match '子会话已结束') {
                        throw "Missing launcher reused a stale exit code ($log)"
                    }
                    Assert-XqParentEnv
                    Write-Output 'PASS shell launcher errors keep the tray terminal open'
                }
                # A fresh plain shell inherits environment variables, not the caller's thread culture.
                $plainCulture = & "$PSHOME\pwsh.exe" -NoProfile -NonInteractive -Command '(Get-Culture).Name + "|" + (Get-UICulture).Name'
                $plain = xq_wintun shell 6>$null
                if ($plain -notcontains "RESULT|1||UTC|test-parent|$env:LANG|$env:LC_ALL|$env:LC_CTYPE|$plainCulture") {
                    throw "Plain shell changed environment: $plain"
                }
                Assert-XqParentEnv

                $us = xq_wintun shell -US 6>$null
                if ($us -notcontains 'RESULT|1|US|PST8PDT|test-parent|en_US.UTF-8|en_US.UTF-8|en_US.UTF-8|en-US|en-US' -or
                    $us -notcontains 'CHILD|en-US|en-US' -or
                    ($us -join "`n") -notmatch '\[TUN:US\]') {
                    throw "Unexpected LA session: $us"
                }
                Assert-XqParentEnv

                $sg = xq_wintun shell -NoEnv -sg 6>$null
                $tzSG = if ([TimeZoneInfo]::Local.Id -ne 'Singapore Standard Time') { 'Asia/Singapore' }
                if ($sg -notcontains "RESULT|1|SG|$tzSG||zh_SG.UTF-8|zh_SG.UTF-8|zh_SG.UTF-8|zh-SG|zh-SG" -or
                    $sg -notcontains 'CHILD|zh-SG|zh-SG' -or
                    ($sg -join "`n") -notmatch '\[TUN:SG\]') {
                    throw "Unexpected Singapore session: $sg"
                }
                Assert-XqParentEnv

                # Verify all 5 additional country regions (JP/DE/KR keep en-US terminal language; HK uses zh-HK; UK uses en-GB)
                foreach ($rc in @(
                    @{ Code='JP'; Tz='Asia/Tokyo';     Loc='en_US.UTF-8'; Cul='en-US' },
                    @{ Code='HK'; Tz='Asia/Hong_Kong'; Loc='zh_HK.UTF-8'; Cul='zh-HK' },
                    @{ Code='DE'; Tz='Europe/Berlin';  Loc='en_US.UTF-8'; Cul='en-US' },
                    @{ Code='UK'; Tz='Europe/London';  Loc='en_GB.UTF-8'; Cul='en-GB' },
                    @{ Code='KR'; Tz='Asia/Seoul';     Loc='en_US.UTF-8'; Cul='en-US' }
                )) {
                    $resR = xq_wintun shell ("-$($rc.Code)") 6>$null
                    $want = "RESULT|1|$($rc.Code)|$($rc.Tz)|test-parent|$($rc.Loc)|$($rc.Loc)|$($rc.Loc)|$($rc.Cul)|$($rc.Cul)"
                    if ($resR -notcontains $want -or $resR -notcontains "CHILD|$($rc.Cul)|$($rc.Cul)" -or ($resR -join "`n") -notmatch "\[TUN:$($rc.Code)\]") {
                        throw "Unexpected $($rc.Code) session: $resR (expected $want)"
                    }
                    Assert-XqParentEnv
                }
                Write-Output 'PASS regional shells (7 countries), child pwsh inheritance, prompt tags and -NoEnv'

                $conflict = xq_wintun shell -US -SG 6>&1 | Out-String
                if ($conflict -notmatch '\[X\]' -or $conflict -match 'RESULT') { throw 'Conflicting regions accepted' }
                $conflict2 = xq_wintun shell -JP -DE 6>&1 | Out-String
                if ($conflict2 -notmatch '\[X\]' -or $conflict2 -match 'RESULT') { throw 'Conflicting JP/DE regions accepted' }
                $env:XQ_WINTUN_ACTIVE = '1'
                $nested = xq_wintun shell -US 6>&1 | Out-String
                if ($nested -notmatch 'exit' -or $nested -match 'RESULT') { throw 'Unexpected nested shell' }
                $nested = xq_wintun shell -NoEnv 6>&1 | Out-String
                if ($nested -notmatch 'exit' -or $nested -match 'xq_proxyoff|xq_unsetproxy|RESULT') { throw 'Unexpected nested -NoEnv advice' }
                $after = @($env:LANG,$env:LC_ALL,$env:LC_CTYPE,(Get-Culture).Name,(Get-UICulture).Name) -join '|'
                if ($after -cne $parent -or $null -ne $env:XQ_WINTUN_REGION) {
                    throw 'Shell settings leaked to parent'
                }
                Write-Output 'PASS plain shell, conflicting regions, nested shell and parent isolation'
            } finally {
                $env:XQ_WINTUN_ACTIVE = $savedActive
                $env:XQ_WINTUN_REGION = $savedRegion
            }
        }

        $values = @('-US','-SG','a=1&b=2','hello world','x|y','a<b>c','^foo','a=b,c;d','(a)','%PATH%','!test!',
                    'https://example.invalid/?a=hello%20world&b=%2F','C:\a b\','','end')
        foreach ($target in 'xq-argv', $other, $echoExe) {
            foreach ($mode in 'run','start') {
                if ($target -eq $echoExe) {
                    $expected = @('--check-noenv') + $values
                    $command = @($mode,'-NoEnv',$target) + $expected
                } else {
                    $expected = $values
                    $command = @($mode,$target) + $expected
                }
                $log = xq_wintun @command 6>&1 | Out-String
                Assert-XqParentEnv
                if ($mode -eq 'run' -and $LASTEXITCODE -ne 17) { throw "Exit code $LASTEXITCODE for $target. $log" }
                if ($mode -eq 'start') {
                    if ($log -match '\[OK\]' -or $log -notmatch 'RootPID=([0-9]+)') { throw "Wrong launcher status: $log" }
                    $process = Get-Process -Id ([int]$Matches[1]) -ErrorAction SilentlyContinue
                    if ($process -and !$process.WaitForExit(10000)) { throw 'Timed out waiting for test launcher' }
                }
                $actual = [IO.File]::ReadAllLines($resultPath)
                if ($actual.Count -ne $expected.Count -or ($actual -join [char]1) -cne ($expected -join [char]1)) {
                    throw "Mismatched argv for $mode $target. Expected $($expected -join ' / '), got $($actual -join ' / ')"
                }
                [IO.File]::Delete($resultPath)
                Write-Output "PASS $mode $([IO.Path]::GetFileName($target)) argv"
            }
        }
        foreach ($value in @('bad"quote', ('bad' + [char]10 + 'line'))) {
            $rejected = $false
            try { xq_wintun run xq-argv $value } catch { $rejected = $true }
            if (!$rejected -or [IO.File]::Exists($resultPath)) { throw 'Unexpected batch invocation' }
        }
        Write-Output 'PASS unsupported batch inputs rejected'
    } finally {
        $env:Path = $oldPath
        foreach ($name in $savedEnv.Keys) {
            [Environment]::SetEnvironmentVariable($name, ($savedEnv[$name] ?? [NullString]::Value))
        }
        Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

# The tray is woken when it already runs, otherwise started by the desktop shell; only then from this terminal.
& {
    # Built in advance under names the function does not use: with dynamic scoping, a stub that read $session
    # when called would see the function's own value, or the test's if the function forgot to set one.
    $currentSession = [Diagnostics.Process]::GetCurrentProcess().SessionId
    $fakeProcesses = @(
        [pscustomobject]@{ Id = 1; SessionId = $currentSession + 1 }
        [pscustomobject]@{ Id = 2; SessionId = $currentSession }
    )
    & {
        function Get-Process {
            param($Name)
            if ($Name -ne 'xq-tun-tray') { throw "Asked for process '$Name'" }
            $fakeProcesses
        }
        $found = @(Get-XqSessionProcess -Name 'xq-tun-tray')
        if ($found.Count -ne 1 -or $found[0].Id -ne 2) { throw 'Processes from other sessions were not ignored' }

        function Get-Service {}
        function Test-XqProxiFyreConfig { [pscustomobject]@{Valid=$true; Host='proxy.test'; Port=16789; Endpoint='proxy.test:16789'} }
        function Test-XqSocks5Upstream($ProxyHost, $ProxyPort) {
            [pscustomobject]@{Socks5Tcp=($ProxyHost -eq 'proxy.test' -and $ProxyPort -eq 16789); UdpAssociate=$true; Error='wrong upstream'}
        }
        $log = xq_wintun status 6>&1 | Out-String
        if ($log -notmatch 'Running \(PID 2\)' -or $log -notmatch 'PASS \(proxy\.test:16789 .*未测试公网') { throw "Wrong tray or handshake status: $log" }

        $fakeProcesses = @($fakeProcesses[0])
        function Test-XqProxiFyreConfig { [pscustomobject]@{Valid=$false; Reason='invalid config'} }
        function Test-XqSocks5Upstream { throw 'Invalid config must not probe an unrelated proxy' }
        $log = xq_wintun status 6>&1 | Out-String
        if ($log -notmatch '托盘\s*: 未运行' -or $log -notmatch '握手\s*: SKIP') { throw "Unexpected status: $log" }
        Write-Output 'PASS status uses the current session and only probes the configured upstream'
    }

    $calls = [System.Collections.Generic.List[string]]::new()
    $state = @{}
    $trayPath = Join-Path $env:LOCALAPPDATA 'xq-wintun\xq-tun-tray.exe'
    # The stubs check the names and paths they are given, so a typo in the function cannot pass unnoticed.
    function Test-Path {
        param($LiteralPath, $PathType)
        if ($LiteralPath -ne $trayPath -or $PathType -ne 'Leaf') { throw "Tested '$LiteralPath' as '$PathType'" }
        $state.Exists
    }
    function Get-Service {
        param($Name)
        if ($Name -ne 'ProxiFyreService') { throw "Asked for service '$Name'" }
        $svc = [pscustomobject]@{ Status = $state.Service }
        $svc | Add-Member -MemberType ScriptMethod -Name Refresh -Value { $this.Status = $state.Service }
        $svc | Add-Member -MemberType ScriptMethod -Name WaitForStatus -Value {
            param($Status) if ($this.Status -ne $Status) { throw "Service is $($this.Status)" }
        }
        $svc
    }
    function Get-XqSessionProcess {
        param($Name)
        if ($Name -ne 'xq-tun-tray') { throw "Asked for process '$Name'" }
        $state.Tray
    }
    function Send-XqTrayShowSignal {
        $calls.Add('Signal')
        # The tray found running exits while it is being woken; one started after that stays.
        if ($state.ExitsWhileWaking) { $state.Tray = $null; $state.ExitsWhileWaking = $false }
        $state.Signal
    }
    function Grant-XqForegroundRights { $calls.Add('Grant') }
    function Start-XqDesktopProcess {
        param($FilePath, $Arguments)
        if ($FilePath -ne $trayPath) { throw "Started '$FilePath'" }
        $calls.Add("Desktop[$Arguments]")
        # Another command started the tray at the same time, so this copy quit at once.
        if ($state.AppearsDuringLaunch) { $state.Tray = $runningTray }
        if ($state.StopsDuringLaunch) { $state.Service = 'Stopped' }
        if ($state.Desktop -and -not $state.LaunchedQuits) { $state.Tray = $runningTray }
        $state.Desktop
    }
    function Start-Process {
        [CmdletBinding()]
        param($FilePath, $ArgumentList, $WorkingDirectory)
        if ($FilePath -ne $trayPath -or $WorkingDirectory -ne $HOME) { throw "Started '$FilePath' in '$WorkingDirectory'" }
        # Some failures, such as an invalid working directory, are non-terminating errors: without -ErrorAction Stop
        # they would pass the catch and be followed by the message that the tray was started.
        if ($PSBoundParameters['ErrorAction'] -ne 'Stop') { throw 'Start-Process was called without -ErrorAction Stop' }
        $calls.Add("Terminal[$ArgumentList]")
        if ($state.TerminalFails) { throw 'Blocked by policy' }
        if (-not $state.LaunchedQuits) { $state.Tray = $runningTray }
    }
    # Not named $tray: through dynamic scoping the function would read this one if it failed to set its own.
    $runningTray = [pscustomobject]@{ Id = 4242 }
    foreach ($case in @(
        @{ Label = 'missing tray'; Exists = $false; Expect = '' }
        @{ Label = 'service stopped'; Service = 'Stopped'; Expect = '' }
        @{ Label = 'start'; Expect = 'Desktop[]' }
        @{ Label = 'service starting'; Service = 'StartPending'; Expect = 'Desktop[]' }
        @{ Label = 'already running'; Tray = $runningTray; Expect = '' }
        @{ Label = 'open running'; Open = $true; Tray = $runningTray; Expect = 'Signal' }
        # A second tray would see the first one's mutex and quit at once, so only report it.
        @{ Label = 'open unresponsive'; Open = $true; Tray = $runningTray; Signal = $false; Expect = 'Signal'; Warn = 'PID 4242' }
        # After a desktop launch, ui signals as well: a tray without --open started at the same moment may have won
        # the single-instance check, and then only the signal opens the window.
        @{ Label = 'open while exiting'; Open = $true; Tray = $runningTray; Signal = $false; ExitsWhileWaking = $true; Expect = 'Signal,Grant,Desktop[--open],Signal' }
        @{ Label = 'open stopped'; Open = $true; Service = 'Stopped'; Expect = 'Grant,Desktop[--open],Signal' }
        # A tray that quits right after starting, for one beaten by a second copy that then quit as well.
        @{ Label = 'open, launched tray quits'; Open = $true; Signal = $false; LaunchedQuits = $true; Expect = 'Grant,Desktop[--open],Signal'; Warn = '随即退出' }
        @{ Label = 'desktop fails'; Desktop = $false; Expect = 'Desktop[],Terminal[]'; Warn = 'explorer' }
        # From the terminal too, ui grants the foreground again and signals after the launch.
        @{ Label = 'open desktop fails'; Open = $true; Desktop = $false; Expect = 'Grant,Desktop[--open],Grant,Terminal[--open],Signal'; Warn = 'explorer' }
        # ui opens the window whatever the service is doing.
        @{ Label = 'open stopped, desktop fails'; Open = $true; Service = 'Stopped'; Desktop = $false; Expect = 'Grant,Desktop[--open],Grant,Terminal[--open],Signal'; Warn = 'explorer' }
        # A tray that stays only while the service runs would quit at once, so nothing is started from here.
        @{ Label = 'service stops during launch'; Desktop = $false; StopsDuringLaunch = $true; Expect = 'Desktop[]' }
        @{ Label = 'started elsewhere'; Desktop = $false; AppearsDuringLaunch = $true; Expect = 'Desktop[]' }
        @{ Label = 'open started elsewhere'; Open = $true; Desktop = $false; AppearsDuringLaunch = $true; Expect = 'Grant,Desktop[--open],Signal' }
        @{ Label = 'open started elsewhere, no answer'; Open = $true; Desktop = $false; AppearsDuringLaunch = $true; Signal = $false; Expect = 'Grant,Desktop[--open],Signal'; Warn = 'PID 4242' }
        @{ Label = 'open started elsewhere, then exits'; Open = $true; Desktop = $false; AppearsDuringLaunch = $true; Signal = $false; ExitsWhileWaking = $true; Expect = 'Grant,Desktop[--open],Signal,Grant,Terminal[--open],Signal'; Warn = 'explorer' }
        # The tray is optional: failing to start it must not stop shell, run or install.ps1.
        @{ Label = 'terminal fails'; Desktop = $false; TerminalFails = $true; Expect = 'Desktop[],Terminal[]'; Warn = '托盘启动失败' }
    )) {
        $state.Exists = $case.Exists -ne $false
        $state.Service = $case.Service ?? 'Running'
        $state.Tray = $case.Tray
        $state.Signal = $case.Signal -ne $false
        $state.ExitsWhileWaking = [bool]$case.ExitsWhileWaking
        $state.Desktop = $case.Desktop -ne $false
        $state.AppearsDuringLaunch = [bool]$case.AppearsDuringLaunch
        $state.StopsDuringLaunch = [bool]$case.StopsDuringLaunch
        $state.TerminalFails = [bool]$case.TerminalFails
        $state.LaunchedQuits = [bool]$case.LaunchedQuits
        $calls.Clear()
        $records = @(Start-XqTrayIfAvailable -OpenWindow:([bool]$case.Open) 6>&1)
        # Warnings come through Write-Host; any other value would be printed by xq_wintun ui and the like.
        $leaked = @($records | Where-Object { $_ -isnot [System.Management.Automation.InformationRecord] })
        if ($leaked.Count) { throw "Tray launch '$($case.Label)' wrote to the output stream: $($leaked -join ',')" }
        $log = $records | Out-String
        # At most one warning, and the expected one.
        $warnings = [regex]::Matches($log, '\[!\]').Count
        if (($calls -join ',') -ne $case.Expect -or $warnings -ne [int][bool]$case.Warn -or
            ($case.Warn -and -not $log.Contains($case.Warn))) {
            throw "Tray launch '$($case.Label)': calls=$($calls -join ',') log=$log"
        }
    }
    Write-Output 'PASS tray wake-up, unresponsive tray, desktop launch, service gate, concurrent start, service stop, quick exit and terminal fallback'

    function Test-XqProxiFyreConfig { [pscustomobject]@{Valid=$true; Host='127.0.0.1'; Port=3066} }
    function Test-XqSocks5Upstream { [pscustomobject]@{Socks5Tcp=$true; UdpAssociate=$true} }
    function Invoke-XqServiceControl { throw 'Already running service should not be restarted' }
    function Enter-XqWinTunSubShell { throw 'Shell launched after service stop' }
    function Invoke-XqWinTunProcess { throw 'Program launched after service stop' }
    foreach ($exists in $false, $true) {
        $state = @{ Service='Running'; Exists=$exists; Desktop=$false; TerminalFails=$true }
        $calls.Clear()
        $log = xq_wintun on 6>&1 | Out-String
        $expected = if ($exists) { 'Desktop[],Terminal[]' } else { '' }
        if (($calls -join ',') -ne $expected -or $log -notmatch '\[OK\].*未重载.*未检测到托盘进程' -or $log -match '已就绪') {
            throw "Unexpected on result without a tray: $log"
        }
    }
    # The service stops while the config and upstream are checked: on must start it, not trust the first snapshot.
    function Test-XqSocks5Upstream { $state.Service = 'Stopped'; [pscustomobject]@{Socks5Tcp=$true; UdpAssociate=$true} }
    function Invoke-XqServiceControl { param($Operation) $calls.Add("Service[$Operation]"); $state.Service = 'Running' }
    $state = @{ Service='Running'; Exists=$false }
    $calls.Clear()
    $log = xq_wintun on 6>&1 | Out-String
    if (($calls -join ',') -ne 'Service[Start]' -or $log -notmatch '\[OK\] ProxiFyreService 已启动') {
        throw "on trusted a stale service status: calls=$($calls -join ',') log=$log"
    }
    # Nested shell must also recheck the service after probing, instead of reporting [OK] on a stale snapshot.
    $savedActive = $env:XQ_WINTUN_ACTIVE
    $savedRoute  = $env:XQ_WINTUN_ROUTE
    $savedPort   = $env:XQ_WINTUN_PORT
    try {
        $env:XQ_WINTUN_ACTIVE = '1'
        $env:XQ_WINTUN_ROUTE  = $null
        $env:XQ_WINTUN_PORT   = $null
        $state = @{ Service='Running'; Exists=$false }
        $log = xq_wintun shell 6>&1 | Out-String
        if ($log -notmatch '\[X\] ProxiFyreService' -or $log -match '\[OK\]') {
            throw "Nested shell trusted a stale service status: $log"
        }
    } finally {
        $env:XQ_WINTUN_ACTIVE = $savedActive
        $env:XQ_WINTUN_ROUTE  = $savedRoute
        $env:XQ_WINTUN_PORT   = $savedPort
    }
    function Test-XqSocks5Upstream { [pscustomobject]@{Socks5Tcp=$true; UdpAssociate=$true} }
    function Invoke-XqServiceControl { throw 'Already running service should not be restarted' }
    $savedActive = $env:XQ_WINTUN_ACTIVE
    $savedRoute  = $env:XQ_WINTUN_ROUTE
    $savedPort   = $env:XQ_WINTUN_PORT
    $savedRoutesFileForTrayTest = $env:XQ_WINTUN_ROUTES_FILE
    try {
        $env:XQ_WINTUN_ACTIVE = $null
        $env:XQ_WINTUN_ROUTE  = $null
        $env:XQ_WINTUN_PORT   = $null
        $env:XQ_WINTUN_ROUTES_FILE = Join-Path ([IO.Path]::GetTempPath()) ("xq-isolated-routes-" + [guid]::NewGuid().ToString('N') + '.json')
        foreach ($command in @(@('on'), @('shell'), @('run','pwsh.exe'), @('start','pwsh.exe'))) {
            $state = @{ Service='Running'; Exists=$true; Desktop=$false; StopsDuringLaunch=$true }
            $calls.Clear()
            $log = xq_wintun @command 6>&1 | Out-String
            if (($calls -join ',') -ne 'Desktop[]' -or $log -notmatch '\[X\] ProxiFyreService' -or $log -match '\[OK\]') {
                throw "Service stopped while waiting for the tray during $command, got $log"
            }
        }
        # 已在会话内时 shell 不会启动程序，但跟踪中断时也不能报告 [OK]。
        & {
            function logman.exe { $global:LASTEXITCODE = 0x80300002 }
            function Start-Sleep {}
            $env:XQ_WINTUN_ACTIVE = '1'
            $state = @{ Service='Running'; Exists=$false }
            $log = xq_wintun shell 6>&1 | Out-String
            if ($log -notmatch '\[X\] 子进程跟踪已中断' -or $log -match '\[OK\]') { throw "会话内 shell 未报告跟踪中断: $log" }
        }
    } finally {
        $env:XQ_WINTUN_ACTIVE = $savedActive
        $env:XQ_WINTUN_ROUTE  = $savedRoute
        $env:XQ_WINTUN_PORT   = $savedPort
        $env:XQ_WINTUN_ROUTES_FILE = $savedRoutesFileForTrayTest
    }
    Write-Output 'PASS optional tray for on and service stop during tray launch for on, shell, run and start'
}

# A unique event name keeps a tray running on this machine out of the test.
& {
    # Whatever a helper writes to the output stream joins its caller's result, and an array of two or more values
    # counts as true in an if, whatever the values are.
    if (@(Grant-XqForegroundRights).Count) { throw 'Grant-XqForegroundRights wrote to the output stream' }
    if (-not ('XqWinTun.NativeMethods' -as [type])) { throw 'Foreground helper failed to compile' }
    # The function swallows errors, so call the import once directly: a wrong DLL or entry point throws here.
    $null = [XqWinTun.NativeMethods]::AllowSetForegroundWindow(-1)
    # The default event name is the contract with the tray. Compare the two sources; the real event stays closed.
    $nameParam = (Get-Command Send-XqTrayShowSignal).ScriptBlock.Ast.Body.ParamBlock.Parameters |
        Where-Object { $_.Name.VariablePath.UserPath -eq 'EventName' }
    $trayEvent = [regex]::Match([IO.File]::ReadAllText((Join-Path $scripts 'xq-tun-tray.cs')),
        'ShowEventName\s*=\s*@"([^"]+)"').Groups[1].Value
    if (-not $trayEvent -or $nameParam.DefaultValue.Value -cne $trayEvent) {
        throw "Show event names differ: script '$($nameParam.DefaultValue.Value)', tray '$trayEvent'"
    }
    $stopParam = (Get-Command Send-XqTrayStopNotice).ScriptBlock.Ast.Body.ParamBlock.Parameters |
        Where-Object { $_.Name.VariablePath.UserPath -eq 'EventName' }
    $trayStopEvent = [regex]::Match([IO.File]::ReadAllText((Join-Path $scripts 'xq-tun-tray.cs')),
        'StopNoticeEventName\s*=\s*@"([^"]+)"').Groups[1].Value
    if (-not $trayStopEvent -or $stopParam.DefaultValue.Value -cne $trayStopEvent) {
        throw "Stop notice event names differ: script '$($stopParam.DefaultValue.Value)', tray '$trayStopEvent'"
    }
    # The callers rely on the default wait, which the README gives as 3 seconds; the calls below all pass their own.
    foreach ($command in 'Send-XqTrayShowSignal', 'Start-XqDesktopProcess') {
        $timeout = (Get-Command $command).ScriptBlock.Ast.Body.ParamBlock.Parameters |
            Where-Object { $_.Name.VariablePath.UserPath -eq 'TimeoutMs' }
        if ($timeout.DefaultValue.Value -ne 3000) { throw "$command waits $($timeout.DefaultValue) ms by default, not 3000" }
    }
    $prefix = 'Local\XqWinTunTrayTest_' + [guid]::NewGuid().ToString('N')
    $fake = @{ Alive = $true; Calls = 0; LateName = $null; LateEvent = $null }
    $readyEvent = $null
    # Records whether the event was already set: the tray takes the foreground as soon as it wakes.
    $grantedAfterSet = [System.Collections.Generic.List[bool]]::new()
    function Grant-XqForegroundRights { $grantedAfterSet.Add([bool]($readyEvent -and $readyEvent.WaitOne(0))) }
    function Get-XqSessionProcess {
        param($Name)
        if ($Name -ne 'xq-tun-tray') { throw "Asked for process '$Name'" }
        $fake.Calls++
        # A tray that is still starting creates its event a moment after the script begins to wait.
        if ($fake.LateName -and $fake.Calls -eq 3) {
            $fake.LateEvent = [Threading.EventWaitHandle]::new($false, [Threading.EventResetMode]::ManualReset, $fake.LateName)
        }
        if ($fake.Alive) { [pscustomobject]@{ Id = 4242 } }
    }
    # Exactly one [bool] must come back, or the callers' if statements would misread it.
    function Invoke-ShowSignal([string]$Name, [int]$TimeoutMs) {
        $result = @(Send-XqTrayShowSignal -EventName $Name -TimeoutMs $TimeoutMs)
        if ($result.Count -ne 1 -or $result[0] -isnot [bool]) { throw "Send-XqTrayShowSignal returned $($result.Count) values" }
        $result[0]
    }
    try {
        $clock = [Diagnostics.Stopwatch]::StartNew()
        if ((Invoke-ShowSignal "$prefix-none" 300) -or $clock.ElapsedMilliseconds -lt 250 -or
            $clock.ElapsedMilliseconds -gt 2000) {
            throw "A running tray without its event was not waited for its 300 ms timeout ($($clock.ElapsedMilliseconds) ms)"
        }
        $fake.Alive = $false
        $fake.Calls = 0
        $clock.Restart()
        # One look at the process list must be enough to stop.
        if ((Invoke-ShowSignal "$prefix-none" 10000) -or $fake.Calls -ne 1 -or $clock.ElapsedMilliseconds -gt 2000) {
            throw "Kept waiting for the show event after the tray exited ($($fake.Calls) checks, $($clock.ElapsedMilliseconds) ms)"
        }
        if ($grantedAfterSet.Count) { throw 'Foreground rights were granted with no event to signal' }
        $fake.Alive = $true
        $fake.Calls = 0
        $fake.LateName = "$prefix-late"
        if (-not (Invoke-ShowSignal $fake.LateName 5000) -or -not $fake.LateEvent -or
            -not $fake.LateEvent.WaitOne(0)) {
            throw 'An event created while waiting was not signalled'
        }
        # An event the script may not open, such as one from an elevated tray, is a failure, not an exception.
        $security = [System.Security.AccessControl.EventWaitHandleSecurity]::new()
        $security.AddAccessRule([System.Security.AccessControl.EventWaitHandleAccessRule]::new(
            [Security.Principal.WindowsIdentity]::GetCurrent().User,
            [System.Security.AccessControl.EventWaitHandleRights]::Synchronize,
            [System.Security.AccessControl.AccessControlType]::Allow))
        $created = $false
        $denied = [System.Threading.EventWaitHandleAcl]::Create($false, [Threading.EventResetMode]::ManualReset,
            "$prefix-denied", [ref]$created, $security)
        $fake.LateName = $null
        $fake.Calls = 0
        # Some sandboxes ignore the event's ACL; the case proves nothing where this session can still open it.
        $probe = $null
        # A denied open throws instead of returning false.
        $deniedSkipped = try { [Threading.EventWaitHandle]::TryOpenExisting("$prefix-denied", [ref]$probe) } catch { $false }
        if ($probe) { $probe.Dispose() }
        try {
            if (-not $deniedSkipped) {
                try { $signalled = Invoke-ShowSignal "$prefix-denied" 5000 }
                catch { throw "An event without access rights raised an error: $_" }
                if ($signalled) { throw 'An event without access rights was reported as signalled' }
                # Waiting cannot help here, so the script gives up at once: a wait would look at the process list.
                if ($fake.Calls) { throw "An event without access rights was waited for ($($fake.Calls) checks)" }
            }
        } finally {
            $denied.Dispose()
        }
        $grantedAfterSet.Clear()
        $readyEvent = [Threading.EventWaitHandle]::new($false, [Threading.EventResetMode]::ManualReset, "$prefix-ready")
        if (-not (Invoke-ShowSignal "$prefix-ready" 3000) -or -not $readyEvent.WaitOne(0)) {
            throw 'Tray show event not signalled'
        }
        if ($grantedAfterSet.Count -ne 1 -or $grantedAfterSet[0]) {
            throw 'Foreground rights were not granted exactly once before the event was set'
        }
        # A named event lives as long as any handle to it. One the script kept open would outlive the tray.
        $readyEvent.Dispose()
        $readyEvent = $null
        $leftOpen = $null
        if ([Threading.EventWaitHandle]::TryOpenExisting("$prefix-ready", [ref]$leftOpen)) {
            $leftOpen.Dispose()
            throw 'Send-XqTrayShowSignal kept a handle to the show event'
        }
    } finally {
        if ($readyEvent) { $readyEvent.Dispose() }
        if ($fake.LateEvent) { $fake.LateEvent.Dispose() }
    }
    if ($deniedSkipped) { Write-Output 'SKIP denied show event (this session can open an event its ACL denies)' }
    else { Write-Output 'PASS denied show event' }
    Write-Output 'PASS tray show event name, default waits and result, late event, early stop after the tray exits, foreground rights first and no handle left'
}

# Some IDE terminals and AI CLIs kill every process in their job when they close. A program started from the
# terminal dies with it; one started through the desktop shell survives and inherits nothing from the terminal.
& {
    $session = [Diagnostics.Process]::GetCurrentProcess().SessionId
    if (-not (Get-Process -Name explorer -ErrorAction SilentlyContinue | Where-Object SessionId -eq $session)) {
        Write-Output 'SKIP desktop launch survival (no explorer.exe in this session)'
        return
    }
    if (-not ('XqTestJob' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.ComponentModel;
using System.Runtime.InteropServices;
public static class XqTestJob {
    // JOBOBJECT_EXTENDED_LIMIT_INFORMATION flattened.
    [StructLayout(LayoutKind.Sequential)]
    struct Limits {
        public long PerProcessUserTimeLimit, PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize, MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass, SchedulingClass;
        public ulong ReadOperations, WriteOperations, OtherOperations, ReadBytes, WriteBytes, OtherBytes;
        public UIntPtr ProcessMemoryLimit, JobMemoryLimit, PeakProcessMemoryUsed, PeakJobMemoryUsed;
    }
    [DllImport("kernel32.dll", SetLastError = true)] static extern IntPtr CreateJobObject(IntPtr attributes, string name);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool SetInformationJobObject(IntPtr job, int infoClass, ref Limits info, int length);
    [DllImport("kernel32.dll", SetLastError = true)] static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE without any breakaway flag.
    public static IntPtr Create() {
        IntPtr job = CreateJobObject(IntPtr.Zero, null);
        if (job == IntPtr.Zero) throw new Win32Exception();
        Limits info = new Limits { LimitFlags = 0x2000 };
        if (!SetInformationJobObject(job, 9, ref info, Marshal.SizeOf(typeof(Limits)))) {
            int error = Marshal.GetLastWin32Error();
            CloseHandle(job);
            throw new Win32Exception(error);
        }
        return job;
    }
    public static void Assign(IntPtr job, IntPtr process) {
        if (!AssignProcessToJobObject(job, process)) throw new Win32Exception();
    }
    public static void Close(IntPtr job) { CloseHandle(job); }
}
'@
    }
    $compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    $dir = Join-Path ([IO.Path]::GetTempPath()) ('xq detach ' + [guid]::NewGuid().ToString('N'))
    # A process name of its own keeps probes of another run, or of another session, out of every count below.
    $probeName = 'xq-detach-probe-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
    $probe = Join-Path $dir "$probeName.exe"
    $source = Join-Path $dir 'probe.cs'
    $quote = { param($text) "'" + [Management.Automation.Language.CodeGeneration]::EscapeSingleQuotedStringContent($text) + "'" }
    $null = [IO.Directory]::CreateDirectory($dir)
    try {
        [IO.File]::WriteAllText($source, @'
using System;
using System.IO;
using System.Threading;
class Probe {
    static void Main(string[] args) {
        string dir = AppDomain.CurrentDomain.BaseDirectory;
        string report = Path.Combine(dir, "probe-" + System.Diagnostics.Process.GetCurrentProcess().Id + ".txt");
        // Written aside and moved into place, so the test never reads half a report.
        File.WriteAllLines(report + ".tmp", new[] { Environment.CurrentDirectory,
            Environment.GetEnvironmentVariable("XQ_WINTUN_ACTIVE") ?? "",
            Environment.GetEnvironmentVariable("XQ_DETACH_MARK") ?? "",
            string.Join("|", args) });
        File.Move(report + ".tmp", report);
        // Stays until the test leaves a stop file, for a minute at most.
        string stop = Path.Combine(dir, "stop");
        for (int i = 0; i < 600 && !File.Exists(stop); i++) Thread.Sleep(100);
    }
}
'@)
        & $compiler /nologo /target:winexe /out:$probe $source
        if ($LASTEXITCODE) { throw 'Probe compilation failed' }
        $failures = @{
            3 = 'Start-XqDesktopProcess reported a failed launch'
            4 = 'it never got the start signal'
            5 = 'the probe it started never reported'
            6 = 'Start-XqDesktopProcess returned something other than one [bool]'
            7 = 'Start-XqDesktopProcess returned before the new process existed'
        }
        # xq_wintun ui passes --open; the quoted value checks that the argument string reaches the program intact.
        $launches = @{
            # Waits for the probe's report, so the probe is known to run inside the job when the job closes.
            Terminal = "`$probe = Start-Process -FilePath $(& $quote $probe) -PassThru; " +
                "`$report = Join-Path $(& $quote $dir) ('probe-' + `$probe.Id + '.txt'); " +
                "while (-not (Test-Path -LiteralPath `$report)) { if ([Environment]::TickCount64 -gt `$deadline) { exit 5 }; Start-Sleep -Milliseconds 20 }"
            # Callers act on the result at once, so the new process must exist by the time it comes back. The long
            # timeout keeps a slow explorer from leaving a probe that appears after the launcher has given up.
            Desktop  = "`$result = @(Start-XqDesktopProcess -FilePath $(& $quote $probe) -Arguments $(& $quote '--open "a b"') -TimeoutMs 10000); " +
                "if (`$result.Count -ne 1 -or `$result[0] -isnot [bool]) { exit 6 }; if (-not `$result[0]) { exit 3 }; " +
                "if (-not (Get-Process -Name $(& $quote $probeName) -ErrorAction SilentlyContinue)) { exit 7 }"
        }
        $killMs = 0
        $survivors = @()
        foreach ($mode in 'Terminal', 'Desktop') {
            $go = Join-Path $dir "go-$mode"
            # Wait until the launcher is in the job, then start the probe from a [TUN]-like environment.
            $command = "`$ErrorActionPreference = 'Stop'; `$deadline = [Environment]::TickCount64 + 30000; " +
                "while (-not (Test-Path -LiteralPath $(& $quote $go))) { if ([Environment]::TickCount64 -gt `$deadline) { exit 4 }; Start-Sleep -Milliseconds 20 }; " +
                ". $(& $quote (Join-Path $scripts 'xq_wintun.ps1')); " +
                "`$env:XQ_WINTUN_ACTIVE = '1'; `$env:XQ_DETACH_MARK = 'terminal'; " + $launches[$mode]
            $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($command))
            $launcher = $null
            $job = [XqTestJob]::Create()
            try {
                # Not the folder the suite runs from, which may be $HOME, so the working-directory check means something.
                $launcher = Start-Process -FilePath (Join-Path $PSHOME 'pwsh.exe') -WindowStyle Hidden -PassThru `
                    -WorkingDirectory $dir -ArgumentList '-NoLogo', '-NoProfile', '-NonInteractive', '-EncodedCommand', $encoded
                [XqTestJob]::Assign($job, $launcher.Handle)
                [IO.File]::WriteAllText($go, '')
                if (-not $launcher.WaitForExit(30000)) { throw "$mode launcher timed out" }
                if ($launcher.ExitCode) {
                    throw "$mode launcher failed: $($failures[$launcher.ExitCode] ?? "exit code $($launcher.ExitCode)")"
                }
            } finally {
                # Closing the last handle kills what is left in the job, as a closing terminal would.
                [XqTestJob]::Close($job)
                # A launcher that never joined the job would otherwise wait for its start signal. Errors here must
                # not replace the one that brought us to this finally block.
                if ($launcher) {
                    try { if (-not $launcher.HasExited) { $launcher.Kill() }; $null = $launcher.WaitForExit(5000) } catch { }
                    $launcher.Dispose()
                }
            }
            $closed = [Diagnostics.Stopwatch]::StartNew()
            if ($mode -eq 'Terminal') {
                # The job ends its processes asynchronously: wait for the probe to go instead of a fixed time.
                while (Get-Process -Name $probeName -ErrorAction SilentlyContinue) {
                    if ($closed.ElapsedMilliseconds -gt 5000) {
                        throw 'A probe started from the terminal outlived its job, so the job does not prove anything'
                    }
                    Start-Sleep -Milliseconds 20
                }
                $killMs = $closed.ElapsedMilliseconds
                # The desktop probe may get the same process id, and must not find this report as its own.
                Remove-Item -Path (Join-Path $dir 'probe-*.txt') -Force
            } else {
                # Twice as long as the job took to end the terminal probe, so a probe still in a job would be gone.
                Start-Sleep -Milliseconds ([Math]::Max(500, 2 * $killMs))
                $survivors = @(Get-Process -Name $probeName -ErrorAction SilentlyContinue)
            }
        }

        if ($survivors.Count -ne 1) { throw "Expected one probe from the desktop shell, found $($survivors.Count)" }
        $survivor = $survivors[0].Id
        $parent = (Get-CimInstance Win32_Process -Filter "ProcessId=$survivor").ParentProcessId
        if ((Get-Process -Id $parent -ErrorAction SilentlyContinue).ProcessName -ne 'explorer') {
            throw "Probe parent $parent is not explorer.exe"
        }
        $report = Join-Path $dir "probe-$survivor.txt"
        # As long as the terminal round allows: a virus scan of the newly built probe can hold up its start.
        for ($i = 0; $i -lt 300 -and -not (Test-Path -LiteralPath $report); $i++) { Start-Sleep -Milliseconds 100 }
        if (-not (Test-Path -LiteralPath $report)) { throw 'The probe started through the desktop shell never reported' }
        $lines = [IO.File]::ReadAllLines($report)
        if ($lines.Count -ne 4 -or $lines[0].TrimEnd('\') -ne $HOME.TrimEnd('\') -or $lines[1] -or $lines[2]) {
            throw "Desktop launch inherited terminal state: $($lines -join ' / ')"
        }
        if ($lines[3] -cne '--open|a b') { throw "Desktop launch arguments arrived as: $($lines[3])" }

        # explorer reports nothing when it cannot start a program, so only a new process counts as a launch. Here the
        # one process the function can see was there before, so the launch must come back as failed after the wait.
        $unseen = @(& {
            function Get-XqSessionProcess { [pscustomobject]@{ Id = 4242 } }
            Start-XqDesktopProcess -FilePath $probe -TimeoutMs 300
        })
        if ($unseen.Count -ne 1 -or $unseen[0] -isnot [bool] -or $unseen[0]) {
            throw "A launch whose process never showed up came back as: $($unseen -join ',')"
        }
        Write-Output 'PASS desktop launch survives a kill-on-close job, starts in the home folder, keeps --open, drops terminal variables and counts only a new process'
    } finally {
        # Probes leave by themselves once the stop file is there; whatever remains is ended. Errors here must not
        # replace the one that brought us to this finally block.
        try { [IO.File]::WriteAllText((Join-Path $dir 'stop'), '') } catch { }
        foreach ($left in @(Get-Process -Name $probeName -ErrorAction SilentlyContinue)) {
            try { if (-not $left.WaitForExit(3000)) { $left.Kill(); $null = $left.WaitForExit(5000) } } catch { } finally { $left.Dispose() }
        }
        # A probe that has just ended can keep its file locked for a moment.
        for ($i = 0; $i -lt 10 -and (Test-Path -LiteralPath $dir); $i++) {
            Remove-Item -LiteralPath $dir -Recurse -Force -ErrorAction SilentlyContinue
            if (Test-Path -LiteralPath $dir) { Start-Sleep -Milliseconds 200 }
        }
    }
}

# Verify stale-config detection (status & on), stop-notice event signaling on off, and Tab completion.
& {
    # 1. StopNotice single-boolean return, zero-wait when absent, and no leaked handle
    $stopPrefix = 'Local\XqWinTunStopTest_' + [guid]::NewGuid().ToString('N')
    $sw = [Diagnostics.Stopwatch]::StartNew()
    $absent = @(Send-XqTrayStopNotice -EventName "$stopPrefix-none")
    if ($absent.Count -ne 1 -or $absent[0] -isnot [bool] -or $absent[0] -or $sw.ElapsedMilliseconds -gt 1000) {
        throw "Unexpected absent stop-notice behavior: $($absent -join ',') ($($sw.ElapsedMilliseconds) ms)"
    }
    $stopEv = [Threading.EventWaitHandle]::new($false, [Threading.EventResetMode]::ManualReset, "$stopPrefix-live")
    try {
        $present = @(Send-XqTrayStopNotice -EventName "$stopPrefix-live")
        if ($present.Count -ne 1 -or $present[0] -isnot [bool] -or -not $present[0] -or -not $stopEv.WaitOne(0)) {
            throw 'Send-XqTrayStopNotice failed to signal live event'
        }
    } finally {
        $stopEv.Dispose()
    }
    $leakedHandle = $null
    if ([Threading.EventWaitHandle]::TryOpenExisting("$stopPrefix-live", [ref]$leakedHandle)) {
        $leakedHandle.Dispose()
        throw 'Send-XqTrayStopNotice leaked an open event handle'
    }

    & {
        function Start-Process {
            [CmdletBinding()]
            param($FilePath, $ArgumentList, $Verb, $WindowStyle, [switch]$Wait, [switch]$PassThru)
            Microsoft.PowerShell.Management\Start-Process -FilePath $FilePath -ArgumentList $ArgumentList -WindowStyle Hidden -Wait -PassThru
        }
        foreach ($case in @(
            @{ Cmd = "Write-Output 'extra'; return 17"; Code = 17 }
            @{ Cmd = "Write-Output 'extra'; return 0"; Code = 0 }
            @{ Cmd = "throw 'failure'"; Code = 1 }
            @{ Cmd = "Write-Output 'extra'"; Code = 1 }
        )) {
            $result = Invoke-XqWinTunAdmin -Command $case.Cmd
            if ($result -isnot [int] -or $result -ne $case.Code) { throw "Invalid control exit code: $result ($($case.Cmd))" }
        }
        Write-Output 'PASS admin command returns one exit code despite extra output or errors'
    }
    # xq_wintun off signals stop notice before stopping a running service, AND still signals notice when already Stopped
    # so a tray latched after an unexpected crash dismisses cleanly when the user runs xq_wintun off.
    & {
        $stopCalls = [System.Collections.Generic.List[string]]::new()
        $svcState = [pscustomobject]@{ Status = 'Running' }
        $svcState | Add-Member -MemberType ScriptMethod -Name Refresh -Value {}
        $svcState | Add-Member -MemberType ScriptMethod -Name WaitForStatus -Value { param($t, $to) }
        function Get-Service { $svcState }
        function Send-XqTrayStopNotice { $stopCalls.Add('Notice'); $true }
        function Stop-Service { $stopCalls.Add('Stop'); $svcState.Status = 'Stopped' }
        function Invoke-XqWinTunAdmin {
            param($Command)
            if ($stopCalls.Count) { throw 'StopNotice should only fire after UAC confirmation' }
            & ([scriptblock]::Create($Command))
        }
        & {
            function Invoke-XqWinTunAdmin { throw 'UAC cancelled' }
            $null = xq_wintun off 6>&1
            if ($stopCalls.Count -or $svcState.Status -ne 'Running') { throw 'Cancelled UAC signalled tray or stopped service' }
        }
        $null = xq_wintun off 6>&1
        if (($stopCalls -join ',') -cne 'Notice,Stop') { throw "Expected Notice,Stop when stopping running service, got $($stopCalls -join ',')" }
        $null = xq_wintun off 6>&1
        if (($stopCalls -join ',') -cne 'Notice,Stop,Notice') { throw "Already-stopped service must still send StopNotice to dismiss a latched tray, got $($stopCalls -join ',')" }
        & {
            $stopCalls.Clear()
            $svcState.Status = 'Running'
            function Invoke-XqWinTunAdmin { Stop-Service; return 2 }
            $null = xq_wintun off 6>&1
            if (($stopCalls -join ',') -cne 'Stop,Notice') { throw 'Missing caller notification after cross-account stop' }
        }
    }

    # Real Session 0 service creation time lookup via CIM (when CIM is accessible outside sandbox)
    $cimRpc = try { Get-CimInstance -ClassName Win32_Service -Filter "Name='RpcSs'" -ErrorAction Stop } catch { $null }
    if ($cimRpc -and $cimRpc.ProcessId -gt 0) {
        $rpcStart = Get-XqServiceStartUtc -ServiceName 'RpcSs'
        if ($null -eq $rpcStart -or $rpcStart -lt [datetime]::new(2020, 1, 1, 0, 0, 0, [DateTimeKind]::Utc)) {
            throw "Get-XqServiceStartUtc failed on real Session 0 service RpcSs: $rpcStart"
        }
    }

    # 2. Stale-config timestamp threshold & status / on reporting
    $t0 = [datetime]::new(2026, 12, 15, 10, 0, 0, [DateTimeKind]::Utc)
    if ((Test-XqConfigStale -ConfigWriteUtc $null -ServiceStartUtc $t0) -or
        (Test-XqConfigStale -ConfigWriteUtc $t0 -ServiceStartUtc $null) -or
        (Test-XqConfigStale -ConfigWriteUtc $t0 -ServiceStartUtc $t0) -or
        (Test-XqConfigStale -ConfigWriteUtc $t0.AddMilliseconds(400) -ServiceStartUtc $t0) -or
        -not (Test-XqConfigStale -ConfigWriteUtc $t0.AddMilliseconds(600) -ServiceStartUtc $t0)) {
        throw 'Test-XqConfigStale threshold check failed'
    }

    # Real disk file gives ConfigWriteUtc in Test-XqProxiFyreConfig
    $tmpCfg = Join-Path ([IO.Path]::GetTempPath()) ('xq-stale-' + [guid]::NewGuid().ToString('N') + '.json')
    $tmpLauncher = Join-Path ([IO.Path]::GetTempPath()) ('xq-launcher-' + [guid]::NewGuid().ToString('N') + '.exe')
    try {
        [IO.File]::WriteAllText($tmpLauncher, '')
        $validObj = [ordered]@{
            bypassLan = $true
            proxies = @([ordered]@{
                enabled = $true
                includeChildren = $true
                appNames = @($tmpLauncher)
                socks5ProxyEndpoint = '127.0.0.1:3066'
                supportedProtocols = @('TCP', 'UDP')
                supportedAddressFamilies = @('IPv4')
            })
        }
        [IO.File]::WriteAllText($tmpCfg, (ConvertTo-Json -InputObject $validObj -Depth 5))
        $realCheck = Test-XqProxiFyreConfig -ConfigPath $tmpCfg -LauncherPath $tmpLauncher
        if (-not $realCheck.Valid -or $null -eq $realCheck.ConfigWriteUtc) {
            throw 'Test-XqProxiFyreConfig did not populate ConfigWriteUtc for an existing file'
        }
    } finally {
        Remove-Item -LiteralPath $tmpCfg, $tmpLauncher -Force -ErrorAction SilentlyContinue
    }


    & {
        $mockSvcStatus = 'Running'
        $mockSvcStart = $t0
        $mockCfgWrite = $t0.AddSeconds(10)
        function Get-Service {
            param($Name)
            if ($Name -eq 'ProxiFyreService') {
                $s = [pscustomobject]@{ Status = $mockSvcStatus; StartType = 'Manual' }
                $s | Add-Member -MemberType ScriptMethod -Name Refresh -Value {}
                $s | Add-Member -MemberType ScriptMethod -Name WaitForStatus -Value {}
                return $s
            }
            $null
        }
        $mockEtwCode = 0
        $etwQueries = [System.Collections.Generic.List[string]]::new()
        function logman.exe {
            $etwQueries.Add($args -join ' ')
            if ($null -eq $mockEtwCode) { throw 'logman 不可用' }
            # 多个退出码依次对应每次查询，用完后重复最后一个
            $global:LASTEXITCODE = @($mockEtwCode)[[Math]::Min($etwQueries.Count, @($mockEtwCode).Count) - 1]
        }
        $etwWaits = [System.Collections.Generic.List[int]]::new()
        function Start-Sleep { param($Milliseconds) $etwWaits.Add($Milliseconds) }
        function Get-XqSessionProcess {}
        function Start-XqTrayIfAvailable {}
        function Get-XqServiceStartUtc { $mockSvcStart }
        function Test-XqProxiFyreConfig {
            [pscustomobject]@{
                Valid = $true; Host = '127.0.0.1'; Port = 3066; Endpoint = '127.0.0.1:3066'
                AddressFamilies = 'IPv4'; DnsMode = 'Direct'; AppCount = 1; ConfigWriteUtc = $mockCfgWrite
            }
        }
        function Test-XqSocks5Upstream { [pscustomobject]@{ Socks5Tcp = $true; UdpAssociate = $true; RelayEndpoint = '127.0.0.1:3066' } }

        function Test-XqEndToEndProtection { throw 'Stale configuration must not trigger a probe' }
        $staleStatus = xq_wintun status -Verify 6>&1 | Out-String
        if ($staleStatus -notmatch '规则配置\s*:\s*WARN.*需重启服务重载' -or $staleStatus -notmatch 'SKIP.*尚未重载') {
            throw "status failed to flag stale config: $staleStatus"
        }
        $staleOn = xq_wintun on 6>&1 | Out-String
        if ($staleOn -notmatch '\[!\].*服务启动后已修改') {
            throw "on failed to warn on stale running config: $staleOn"
        }
        function Enter-XqWinTunSubShell { throw 'shell must refuse when running service has not reloaded modified config' }
        function Invoke-XqWinTunProcess { throw 'run/start must refuse when running service has not reloaded modified config' }
        foreach ($blockedCmd in @(@('shell'), @('run', 'cmd.exe', '/c', 'echo'), @('start', 'cmd.exe'))) {
            $blockedOut = xq_wintun @blockedCmd 6>&1 | Out-String
            if ($blockedOut -notmatch '\[X\].*尚未重载') {
                throw "Expected stale config refusal for $($blockedCmd -join ' '), got: $blockedOut"
            }
        }

        # Freshly reloaded service (service started after config write) -> PASS and no warning
        $mockCfgWrite = $t0.AddSeconds(-5)
        $freshStatus = xq_wintun status 6>&1 | Out-String
        if ($freshStatus -notmatch '规则配置\s*:\s*PASS' -or $freshStatus -match '需重启服务重载') {
            throw "status falsely flagged fresh config: $freshStatus"
        }
        $freshOn = xq_wintun on 6>&1 | Out-String
        if ($freshOn -match '\[!\]') {
            throw "on falsely warned on fresh config: $freshOn"
        }

        # Stopped service -> even if config was just edited, status should report PASS (not WARN)
        $mockSvcStatus = 'Stopped'
        $mockCfgWrite = $t0.AddSeconds(30)
        $stoppedStatus = xq_wintun status 6>&1 | Out-String
        if ($stoppedStatus -notmatch '规则配置\s*:\s*PASS') {
            throw "status flagged stale config while service is Stopped: $stoppedStatus"
        }

        # ETW 会话按 logman 退出码判断，不需要管理员权限。只在服务运行时查询，不改动调用方的 LASTEXITCODE
        # 服务刚启动时会话还没建立，0x80071068 是其他程序启停时的偶发错误，都要重查
        $lostText = 'Not running .*新的 \[TUN\] 子进程会直连.*xq_wintun off 后再 xq_wintun on'
        foreach ($case in @(
            @{ Svc = 'Running';      Queries = 1; Red = $false; Code = 0;                      Text = 'Running$' }
            @{ Svc = 'Running';      Queries = 1; Red = $false; Code = 0x80070005;             Text = 'Running \(当前账户无权查看' }
            @{ Svc = 'Running';      Queries = 3; Red = $false; Code = 0x80300002, 0x80071068, 0; Text = 'Running$' }
            @{ Svc = 'Running';      Queries = 6; Red = $true;  Code = 0x80300002;             Text = $lostText }
            @{ Svc = 'Running';      Queries = 6; Red = $true;  Code = 0x80300002, 0x80071068; Text = $lostText }
            @{ Svc = 'Running';      Queries = 6; Red = $true;  Code = 0x80071068, 0x80300002; Text = $lostText }
            @{ Svc = 'Running';      Queries = 6; Red = $false; Code = 0x80071068;             Text = 'UNVERIFIED \(' }
            @{ Svc = 'Running';      Queries = 1; Red = $false; Code = $null;                  Text = 'UNVERIFIED \(' }
            @{ Svc = 'StartPending'; Queries = 0; Red = $false; Code = 0x80300002;             Text = 'SKIP \(ProxiFyreService 未运行\)$' }
            @{ Svc = 'Stopped';      Queries = 0; Red = $false; Code = 0x80300002;             Text = 'SKIP \(ProxiFyreService 未运行\)$' }
        )) {
            $mockSvcStatus = $case.Svc
            $mockEtwCode = $case.Code
            $etwQueries.Clear()
            $etwWaits.Clear()
            $global:LASTEXITCODE = 77
            $etwLine = @(xq_wintun status 6>&1 | Where-Object { "$_" -match '^\s*ETW 进程树会话\s*:' })
            $expectedQueries = @('query ProxiFyreProcessTree -ets') * $case.Queries
            $expectedWaits = @(500) * [Math]::Max($case.Queries - 1, 0)
            if ($etwLine.Count -ne 1 -or "$($etwLine[0])" -cnotmatch ":\s*$($case.Text)" -or
                ($etwLine[0].MessageData.ForegroundColor -eq 'Red') -ne $case.Red -or
                ($etwQueries -join ',') -cne ($expectedQueries -join ',') -or ($etwWaits -join ',') -cne ($expectedWaits -join ',') -or
                $global:LASTEXITCODE -ne 77) {
                throw "status 的 ETW 状态错误: svc=$($case.Svc) code=$($case.Code) line=$etwLine query=$($etwQueries -join ',') wait=$($etwWaits -join ',') LASTEXITCODE=$global:LASTEXITCODE"
            }
        }
        Write-Output 'PASS status 在普通权限下区分 ETW 会话存在、中断、无法确认和服务未运行'
    }
    Write-Output 'PASS stale-config detection in status/on and stop-notice signaling in off'

    # 3. Tab completion via CommandCompletion::CompleteInput (end-of-line, mid-line cursor, quoted tokens, routes, and .\ path fallback)
    $tmpRoutesForComp = Join-Path ([IO.Path]::GetTempPath()) ('xq-comp-routes-' + [guid]::NewGuid().ToString('N') + '.json')
    $savedRoutesEnv = $env:XQ_WINTUN_ROUTES_FILE
    try {
        $env:XQ_WINTUN_ROUTES_FILE = $tmpRoutesForComp
        function Get-XqCompletions([string]$Line, [int]$Cursor = -1) {
            $pos = if ($Cursor -ge 0) { $Cursor } else { $Line.Length }
            $comp = [System.Management.Automation.CommandCompletion]::CompleteInput($Line, $pos, $null)
            @($comp.CompletionMatches | Where-Object ResultType -eq 'ParameterValue' | ForEach-Object CompletionText)
        }
        $rootComps = Get-XqCompletions 'xq_wintun '
        if (($rootComps -join ',') -cne 'status,on,off,ui,tray,route,shell,run,start,diag,update') {
            throw "Unexpected root completions: $($rootComps -join ',')"
        }
        if (((Get-XqCompletions 'xq_wintun sh') -join ',') -cne 'shell') {
            throw 'Prefix completion for sh failed'
        }
        if (((Get-XqCompletions 'xq_wintun diag ') -join ',') -cne '-NoNetwork') {
            throw 'Diag -NoNetwork completion failed'
        }
        if (((Get-XqCompletions 'xq_wintun update -') -join ',') -cne '-Check') {
            throw 'Update -Check completion failed'
        }
        if (((Get-XqCompletions 'xq_wintun ro') -join ',') -cne 'route') {
            throw 'Prefix completion for ro failed'
        }
        if (((Get-XqCompletions 'xq_wintun route ') -join ',') -cne 'list,nodes,set,ping,verify,alias,default,refresh,sync-pf') {
            throw 'Unexpected route subcommand completions'
        }
        if (((Get-XqCompletions 'xq_wintun route default u') -join ',') -cne 'us,uk') {
            throw 'Route default completion failed'
        }
        if (((Get-XqCompletions 'xq_wintun route set u') -join ',') -cne 'us,uk') {
            throw 'Route name completion after route set failed'
        }
        if (((Get-XqCompletions 'xq_wintun route ping a') -join ',') -cne 'all') {
            throw 'Ping all completion failed'
        }
        # Mid-word / mid-line cursor completion (cursor right after 'sh' while ' -US' sits to the right)
        if (((Get-XqCompletions 'xq_wintun sh -US' 12) -join ',') -cne 'shell') {
            throw 'Mid-line cursor completion before trailing arguments failed'
        }
        # Quoted token completion & mutual exclusion with quotes
        if (((Get-XqCompletions "xq_wintun 'sh") -join ',') -cne "'shell'") {
            throw 'Single-quoted subcommand completion failed'
        }
        if (((Get-XqCompletions "xq_wintun 'shell' '-US' ") -join ',') -cne '-Route,-Port,-NoEnv') {
            throw 'Quoted region argument failed mutual-exclusion filtering'
        }
        if (((Get-XqCompletions 'xq_wintun shell ') -join ',') -cne '-Route,-Port,-US,-SG,-JP,-HK,-DE,-UK,-KR,-NoRegion,-NoEnv') {
            throw 'Unexpected shell completions'
        }
        if (((Get-XqCompletions 'xq_wintun route alias us my-us -Region ') -join ',') -cne 'US,SG,JP,HK,DE,UK,KR,none') {
            throw 'Unexpected route alias -Region completions'
        }
        if (((Get-XqCompletions 'xq_wintun shell -Route ') -join ',') -cne 'us,sg,jp,hk,de,uk,kr,v2rayn') {
            throw 'Route alias completion after shell -Route failed'
        }
        if (((Get-XqCompletions 'xq_wintun shell -Port 1700') -join ',') -cne '17001,17002,17003,17004,17005,17006,17007') {
            throw 'Port completion after shell -Port failed'
        }
        if (((Get-XqCompletions 'xq_wintun shell -Route us -US ') -join ',') -cne '-NoEnv') {
            throw 'Mutually exclusive route/region was not filtered out in shell completion'
        }
        if ((Get-XqCompletions 'xq_wintun shell -Route us -sg -noenv ').Count -ne 0) {
            throw 'Exhausted shell options should return no completions'
        }
        # run / start: empty word leaves room for PowerShell's native file/command fallback; '-' offers flags
        if ((Get-XqCompletions 'xq_wintun run ').Count -ne 0) {
            throw 'Empty word after run should yield to native file fallback instead of forcing flags'
        }
        $pathFallback = [System.Management.Automation.CommandCompletion]::CompleteInput('xq_wintun run .\', 16, $null)
        if (-not ($pathFallback.CompletionMatches | Where-Object { $_.ResultType -in 'ProviderItem', 'ProviderContainer' })) {
            throw 'Native relative file path fallback after xq_wintun run .\ was broken'
        }
        if (((Get-XqCompletions 'xq_wintun run -') -join ',') -cne '-Route,-Port,-NoEnv,--') {
            throw 'Unexpected run flag completions'
        }
        if (((Get-XqCompletions 'xq_wintun run -Route j') -join ',') -cne 'jp') {
            throw 'Route alias completion after run -Route failed'
        }
        if ((Get-XqCompletions 'xq_wintun run -Route jp ').Count -ne 0) {
            throw 'Empty word after run -Route jp should yield to native file fallback'
        }
        if ((Get-XqCompletions 'xq_wintun run curl.exe -').Count -ne 0) {
            throw 'Options after target executable should not complete xq_wintun flags'
        }
        if ((Get-XqCompletions 'xq_wintun on ').Count -ne 0) {
            throw 'Subcommand on should not offer extra flag completions'
        }

        [IO.File]::WriteAllText($tmpRoutesForComp, '{"routes":[{"name":"lab-west","port":18201},{"name":"lab-east","port":18202}]}')
        foreach ($position in 'route set','route alias','route ping','route default','shell -Route','run -Route','start -Route') {
            $names = Get-XqCompletions "xq_wintun $position lab-"
            if (($names -join ',') -cne 'lab-west,lab-east') { throw "Custom aliases after $position missing: $names" }
        }
        foreach ($verb in 'shell','run','start') {
            $ports = Get-XqCompletions "xq_wintun $verb -Port 182"
            if (($ports -join ',') -cne '18201,18202') { throw "Custom ports after $verb -Port missing: $ports" }
        }
    } finally {
        $env:XQ_WINTUN_ROUTES_FILE = $savedRoutesEnv
        Remove-Item -LiteralPath $tmpRoutesForComp -Force -ErrorAction SilentlyContinue
    }
    Write-Output 'PASS xq_wintun PowerShell Tab completion'

    # 4. Multi-route slot merge, target resolution, prompt tags, and mock Named Pipe / HTTP Mihomo IPC
    $routeTmp = Join-Path ([IO.Path]::GetTempPath()) ('xq-route-test-' + [guid]::NewGuid().ToString('N'))
    $null = [IO.Directory]::CreateDirectory($routeTmp)
    $savedRoutesFile = $env:XQ_WINTUN_ROUTES_FILE
    try {
        $routesFile = Join-Path $routeTmp 'routes.json'
        $baseExe = Join-Path $routeTmp 'xq-tun-run.exe'
        $cfgFile = Join-Path $routeTmp 'app-config.json'
        [IO.File]::WriteAllText($baseExe, 'base-launcher-bytes')
        $env:XQ_WINTUN_ROUTES_FILE = $routesFile

        $rcfg = Get-XqRoutesConfig
        $baseObj = [ordered]@{
            logLevel = 'Info'
            bypassLan = $true
            dns = [ordered]@{ mode = 'Direct' }
            proxies = @(
                [ordered]@{
                    id = 'karing-local'
                    enabled = $true
                    appNames = @($baseExe, 'ms-teams.exe')
                    includeChildren = $true
                    socks5ProxyEndpoint = '127.0.0.1:3066'
                    supportedProtocols = @('TCP', 'UDP')
                    supportedAddressFamilies = @('IPv4')
                },
                [ordered]@{
                    id = 'user-custom-rule'
                    enabled = $true
                    appNames = @('C:\Tools\custom.exe')
                    includeChildren = $true
                    socks5ProxyEndpoint = '127.0.0.1:19999'
                    supportedProtocols = @('TCP', 'UDP')
                    supportedAddressFamilies = @('IPv4')
                }
            )
            excludes = @('karing.exe')
        }
        $merged = Merge-XqProxiFyreRouteSlots -ConfigJson (ConvertTo-Json -InputObject $baseObj -Depth 8) -RoutesConfig $rcfg -BaseLauncherPath $baseExe
        [IO.File]::WriteAllText($cfgFile, $merged, [Text.UTF8Encoding]::new($false))
        $pfRes = Test-XqProxiFyreConfig -ConfigPath $cfgFile -LauncherPath $baseExe
        if (-not $pfRes.Valid -or $pfRes.RuleCount -ne 10) {
            throw "Expected 10 valid rules (primary + custom + 8 slots), got Valid=$($pfRes.Valid) Count=$($pfRes.RuleCount) Reason=$($pfRes.Reason)"
        }
        $mergedObj = ConvertFrom-Json -InputObject $merged -NoEnumerate
        if (($mergedObj.proxies[0].appNames -join ',') -notmatch 'ms-teams\.exe' -or $mergedObj.proxies[1].id -ne 'user-custom-rule') {
            throw 'Slot merge lost primary custom apps or non-managed rule'
        }
        if ($mergedObj.excludes -notcontains 'verge-mihomo.exe' -or $mergedObj.excludes -notcontains 'verge-mihomo-alpha.exe' -or
            $mergedObj.excludes -notcontains 'karing.exe') {
            throw 'Slot merge did not add both Verge cores while keeping existing excludes'
        }
        # Idempotent re-merge must produce identical rule count
        $merged2 = Merge-XqProxiFyreRouteSlots -ConfigJson $merged -RoutesConfig $rcfg -BaseLauncherPath $baseExe
        if ((ConvertFrom-Json $merged2 -NoEnumerate).proxies.Count -ne 10) {
            throw 'Re-merging route slots duplicated managed rules'
        }

        # Target resolution by alias and by port
        $tUs = Resolve-XqRouteTarget -RouteName 'us' -RoutesConfig $rcfg -ProxiFyreConfig $pfRes -BaseLauncherPath $baseExe
        if (-not $tUs.IsCustom -or $tUs.Port -ne 17001 -or $tUs.DefaultRegion -ne 'US' -or $tUs.LauncherPath -notlike '*\routes\xq-tun-run-17001.exe') {
            throw "Unexpected resolution for -Route us: $($tUs | ConvertTo-Json -Compress)"
        }
        $tPort = Resolve-XqRouteTarget -RoutePort 16880 -RoutesConfig $rcfg -ProxiFyreConfig $pfRes -BaseLauncherPath $baseExe
        if ($tPort.Name -ne 'v2rayn' -or $tPort.Mode -ne 'direct' -or $tPort.Port -ne 16880) {
            throw "Unexpected resolution for -Port 16880: $($tPort | ConvertTo-Json -Compress)"
        }
        $tPrimaryPort = Resolve-XqRouteTarget -RoutePort 3066 -RoutesConfig $rcfg -ProxiFyreConfig $pfRes -BaseLauncherPath $baseExe
        if ($tPrimaryPort.LauncherPath -ne $baseExe -or $tPrimaryPort.Name -or $tPrimaryPort.Mode -ne 'default') {
            throw 'Primary port 3066 should fall back to main launcher when no dedicated slot exists'
        }
        $unsyncedFailed = $false
        try { $null = Resolve-XqRouteTarget -RoutePort 17999 -RoutesConfig $rcfg -ProxiFyreConfig $pfRes -BaseLauncherPath $baseExe } catch { $unsyncedFailed = $true }
        if (-not $unsyncedFailed) { throw 'Unsynced port 17999 should fail target resolution' }

        # Prompt tag formatting (dedup matching route/region, combine distinct ones)
        if ((Get-XqTunPromptTag -RouteName '' -Region '') -cne 'TUN' -or
            (Get-XqTunPromptTag -RouteName 'us' -Region 'US') -cne 'TUN:us' -or
            (Get-XqTunPromptTag -RouteName 'jp' -Region 'US') -cne 'TUN:jp|US' -or
            (Get-XqTunPromptTag -RouteName '' -Region 'SG') -cne 'TUN:SG') {
            throw 'Unexpected Get-XqTunPromptTag formatting'
        }

        # Node fuzzy matching (exact, unique substring, ambiguous rejection, not-found rejection)
        $cands = @('AUTO', 'dmit', 'dmitATT', 'JP-VLESS+Reality', 'SG-VLESS+Reality', 'v2rayN-16880')
        if ((Resolve-XqMihomoNodeName -Query 'dmit' -Candidates $cands) -cne 'dmit') { throw 'Exact node match failed' }
        if ((Resolve-XqMihomoNodeName -Query 'JP-VLESS' -Candidates $cands) -cne 'JP-VLESS+Reality') { throw 'Unique substring match failed' }
        $ambigRejected = $false
        try { $null = Resolve-XqMihomoNodeName -Query 'VLESS' -Candidates $cands } catch { $ambigRejected = $true }
        if (-not $ambigRejected) { throw 'Ambiguous substring match should throw' }

        # Real in-process HTTP + Named Pipe mock servers for PowerShell Mihomo API (HTTP also verifies bypassing HTTP_PROXY)
        $secretToken = 'mock-secret-42'
        $httpState = [hashtable]::Synchronized(@{ Selected = 'AUTO'; Refreshed = $false; LastPutBody = ''; Error = $null })
        $tcpSrv = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, 0)
        $tcpSrv.Start()
        $httpPort = ([System.Net.IPEndPoint]$tcpSrv.LocalEndpoint).Port
        $httpPs = [powershell]::Create().AddScript({
            param($Listener, $ExpectedSecret, $State)
            try {
                for ($n = 0; $n -lt 24; $n++) {
                    $cli = $Listener.AcceptTcpClient()
                    try {
                        $ns = $cli.GetStream()
                        $ms = [IO.MemoryStream]::new()
                        $buf = [byte[]]::new(4096)
                        $headerEnd = -1; $contentLen = 0
                        while ($true) {
                            $r = $ns.Read($buf, 0, $buf.Length)
                            if ($r -le 0) { break }
                            $ms.Write($buf, 0, $r)
                            $all = $ms.ToArray()
                            if ($headerEnd -lt 0) {
                                for ($k = 0; $k -le $all.Length - 4; $k++) {
                                    if ($all[$k] -eq 13 -and $all[$k+1] -eq 10 -and $all[$k+2] -eq 13 -and $all[$k+3] -eq 10) {
                                        $headerEnd = $k
                                        $hStr = [Text.Encoding]::ASCII.GetString($all, 0, $headerEnd)
                                        if ($hStr -match '(?i)Content-Length:\s*(\d+)') { $contentLen = [int]$Matches[1] }
                                        break
                                    }
                                }
                            }
                            if ($headerEnd -ge 0 -and ($all.Length - ($headerEnd + 4)) -ge $contentLen) { break }
                        }
                        $bytes = $ms.ToArray()
                        $headText = [Text.Encoding]::ASCII.GetString($bytes, 0, $headerEnd)
                        $bodyText = if ($contentLen -gt 0) { [Text.Encoding]::UTF8.GetString($bytes, $headerEnd + 4, $contentLen) } else { '' }
                        $parts = (($headText -split "`r`n")[0]) -split ' '
                        $meth = $parts[0]; $path = $parts[1]
                        $usGrpEnc = [Uri]::EscapeDataString('美国出口')
                        $defEnc   = [Uri]::EscapeDataString('default')
                        $jpNodeEnc = [Uri]::EscapeDataString('JP-日本-01')
                        if ($headText -notmatch ("(?i)Authorization:\s*Bearer\s+" + [regex]::Escape($ExpectedSecret))) {
                            $resp = "HTTP/1.1 401 Unauthorized`r`nConnection: close`r`n`r`n{`"message`":`"unauthorized`"}"
                        } elseif ($meth -eq 'GET' -and $path -eq '/proxies') {
                            $json = '{"proxies":{"美国出口":{"name":"美国出口","type":"Selector","now":"' + $State.Selected + '","all":["REJECT","dmit","JP-VLESS+Reality","JP-日本-01","节点中文","v2rayN-16880"]},"日本出口":{"name":"日本出口","type":"Selector","now":"JP-日本-01","all":["REJECT","JP-日本-01"]},"default":{"name":"default","type":"Selector","now":"dmit","history":[{"delay":46}]},"JP-VLESS+Reality":{"name":"JP-VLESS+Reality","type":"Vless","history":[{"delay":55}]}}}'
                            $resp = "HTTP/1.1 200 OK`r`nContent-Type: application/json`r`nConnection: close`r`n`r`n$json"
                        } elseif ($meth -eq 'GET' -and $path -eq "/proxies/$usGrpEnc") {
                            $json = '{"name":"美国出口","type":"Selector","now":"' + $State.Selected + '","all":["REJECT","dmit","JP-VLESS+Reality","JP-日本-01","节点中文","v2rayN-16880"]}'
                            $resp = "HTTP/1.1 200 OK`r`nContent-Type: application/json`r`nConnection: close`r`n`r`n$json"
                        } elseif ($meth -eq 'PUT' -and $path -eq "/proxies/$usGrpEnc") {
                            $State.LastPutBody = $bodyText
                            $pObj = ConvertFrom-Json -InputObject $bodyText
                            $State.Selected = [string]$pObj.name
                            $resp = "HTTP/1.1 204 No Content`r`nConnection: close`r`n`r`n"
                        } elseif ($meth -eq 'GET' -and $path -like "/group/$usGrpEnc/delay*") {
                            $resp = "HTTP/1.1 200 OK`r`nContent-Type: application/json`r`nConnection: close`r`n`r`n{`"dmit`":145,`"JP-VLESS+Reality`":52}"
                        } elseif ($meth -eq 'GET' -and $path -like "/proxies/$defEnc/delay*") {
                            $resp = "HTTP/1.1 200 OK`r`nContent-Type: application/json`r`nConnection: close`r`n`r`n{`"delay`":46}"
                        } elseif ($meth -eq 'GET' -and $path -like '/providers/proxies/my-sub/dmit/healthcheck*') {
                            $resp = "HTTP/1.1 200 OK`r`nContent-Type: application/json`r`nConnection: close`r`n`r`n{`"delay`":160}"
                        } elseif ($meth -eq 'GET' -and $path -like "/providers/proxies/my-sub/$jpNodeEnc/healthcheck*") {
                            $resp = "HTTP/1.1 200 OK`r`nContent-Type: application/json`r`nConnection: close`r`n`r`n{`"delay`":37}"
                        } elseif ($meth -eq 'GET' -and $path -eq '/providers/proxies') {
                            $resp = "HTTP/1.1 200 OK`r`nContent-Type: application/json`r`nConnection: close`r`n`r`n{`"providers`":{`"my-sub`":{`"name`":`"my-sub`",`"vehicleType`":`"HTTP`",`"proxies`":[{`"name`":`"dmit`",`"type`":`"Vless`",`"history`":[{`"delay`":160}]},{`"name`":`"JP-日本-01`",`"type`":`"Vless`",`"history`":[{`"delay`":37}]},{`"name`":`"节点中文`",`"type`":`"Vless`",`"history`":[{`"delay`":88}]}]}}}"
                        } elseif ($meth -eq 'PUT' -and $path -eq '/providers/proxies/my-sub') {
                            $State.Refreshed = $true
                            $resp = "HTTP/1.1 204 No Content`r`nConnection: close`r`n`r`n"
                        } else {
                            $resp = "HTTP/1.1 404 Not Found`r`nConnection: close`r`n`r`n{`"message`":`"not found: $path`"}"
                        }
                        $outBytes = [Text.Encoding]::UTF8.GetBytes($resp)
                        $ns.Write($outBytes, 0, $outBytes.Length)
                        $ns.Flush()
                    } finally {
                        $cli.Dispose()
                    }
                }
            } catch {
                $State.Error = $_.Exception.Message
            } finally {
                $Listener.Stop()
            }
        }).AddParameters(@{ Listener = $tcpSrv; ExpectedSecret = $secretToken; State = $httpState })
        $httpAsync = $httpPs.BeginInvoke()
        $savedHttpProxy = $env:HTTP_PROXY
        $savedDefaultProxy = [System.Net.Http.HttpClient]::DefaultProxy
        $savedActive = $env:XQ_WINTUN_ACTIVE
        try {
            $env:HTTP_PROXY = 'http://127.0.0.1:1'
            [System.Net.Http.HttpClient]::DefaultProxy = [System.Net.WebProxy]::new('http://127.0.0.1:1', $false)
            $env:XQ_WINTUN_MIHOMO_ENDPOINT = "http://127.0.0.1:$httpPort"
            $env:XQ_WINTUN_MIHOMO_SECRET   = $secretToken

            # 1. route set with '+' node name (2 calls)
            $setOut = xq_wintun route set us JP-VLESS 6>&1 | Out-String
            if ($setOut -notmatch 'JP-VLESS\+Reality' -or $setOut -notmatch 'Clash Verge 重启后会恢复' -or $httpState.Selected -cne 'JP-VLESS+Reality') {
                throw "route set via HTTP failed: $setOut (selected=$($httpState.Selected))"
            }
            # 2. route set with multibyte UTF-8 Chinese node name (2 calls)
            $setCnOut = xq_wintun route set 17001 节点中文 6>&1 | Out-String
            if ($httpState.Selected -cne '节点中文') {
                throw "route set with UTF-8 Chinese node name failed: $setCnOut (body=$($httpState.LastPutBody))"
            }
            # 3. route ping all (1 call)
            $pingOut = xq_wintun route ping all 6>&1 | Out-String
            if ($pingOut -notmatch 'JP-VLESS\+Reality' -or $pingOut -notmatch '52') {
                throw "route ping all failed: $pingOut"
            }
            # 4. route refresh (2 calls)
            $refOut = xq_wintun route refresh 6>&1 | Out-String
            if (-not $httpState.Refreshed -or $refOut -notmatch 'my-sub') {
                throw "route refresh failed: $refOut"
            }
            # 5. route list (2 calls: /proxies + /providers/proxies -> merges provider delay 88ms)
            $listOut = xq_wintun route list 6>&1 | Out-String
            if ($listOut -notmatch '节点中文' -or $listOut -notmatch '88ms' -or $listOut -notmatch 'v2rayn') {
                throw "route list output unexpected (missing provider delay?): $listOut"
            }
            # 6. route nodes (2 calls -> merges provider node type Vless & delay 160ms for dmit)
            $nodesOut = xq_wintun route nodes dmit 6>&1 | Out-String
            if ($nodesOut -notmatch 'dmit' -or $nodesOut -notmatch 'Vless' -or $nodesOut -notmatch '160ms') {
                throw "route nodes did not merge provider metadata: $nodesOut"
            }
            # 7. route ping dmit (3 calls -> uses /providers/proxies/my-sub/dmit/healthcheck instead of 404 /proxies/dmit/delay)
            $pingProvOut = xq_wintun route ping dmit 6>&1 | Out-String
            if ($pingProvOut -notmatch '\[OK\].*dmit.*160 ms') {
                throw "route ping provider node failed: $pingProvOut"
            }
            # 8. route ping default (3 calls -> exact top-level group match) and substring '日本' (3 calls -> must NOT collide with top-level group '日本出口')
            $pingTopOut = xq_wintun route ping default 6>&1 | Out-String
            if ($pingTopOut -notmatch '\[OK\].*default.*46 ms') {
                throw "route ping top-level proxy failed: $pingTopOut"
            }
            $pingSubOut = xq_wintun route ping 日本 6>&1 | Out-String
            if ($pingSubOut -notmatch '\[OK\].*JP-日本-01.*37 ms') {
                throw "route ping substring collided with top-level group name: $pingSubOut"
            }
            # 9. Bare route defaults to list even with no subcommand arguments (2 calls each -> total 24).
            $env:XQ_WINTUN_ACTIVE = $null
            $listDefaultOut = xq_wintun route 6>&1 | Out-String
            & {
                Set-StrictMode -Version Latest
                . (Join-Path $scripts 'xq_wintun.ps1')
                $strictListOut = xq_wintun route 6>&1 | Out-String
                if ($listDefaultOut -notmatch '88ms' -or $strictListOut -cne $listDefaultOut) {
                    throw "Strict mode changed xq_wintun route output: $strictListOut"
                }
                $strictError = try { $null.Missing; '' } catch { $_.FullyQualifiedErrorId }
                if ($strictError -ne 'PropertyNotFoundStrict') { throw 'xq_wintun disabled strict mode in the caller' }
            }
            # 10. route alias (pure local, no API call)
            $aliasOut = xq_wintun route alias us claude-us -Region SG 6>&1 | Out-String
            $reloadedCfg = Get-XqRoutesConfig
            $renamed = @($reloadedCfg.routes | Where-Object { $_.port -eq 17001 }) | Select-Object -First 1
            if (-not $renamed -or $renamed.name -cne 'claude-us' -or $renamed.region -cne 'SG') {
                throw "route alias persistence failed: $aliasOut"
            }
            if ($httpState.Error) { throw "Mock HTTP server error: $($httpState.Error)" }
        } finally {
            $env:XQ_WINTUN_ACTIVE = $savedActive
            $env:HTTP_PROXY = $savedHttpProxy
            [System.Net.Http.HttpClient]::DefaultProxy = $savedDefaultProxy
            try { $tcpSrv.Stop() } catch {}
            $null = $httpAsync.AsyncWaitHandle.WaitOne(3000)
            $httpPs.Dispose()
        }

        # Real Named Pipe loopback test (when outside AppContainer pipe namespace isolation)
        $canPipe = $false
        $probePipeName = 'xq-ps-probe-' + [guid]::NewGuid().ToString('N')
        $probePsSrv = [powershell]::Create().AddScript({
            param($N)
            $s = [System.IO.Pipes.NamedPipeServerStream]::new($N, [System.IO.Pipes.PipeDirection]::InOut, 1)
            try { $s.WaitForConnection() } catch {} finally { $s.Dispose() }
        }).AddArgument($probePipeName)
        $probeAsync = $probePsSrv.BeginInvoke()
        Start-Sleep -Milliseconds 60
        $probeCli = [System.IO.Pipes.NamedPipeClientStream]::new('.', $probePipeName, [System.IO.Pipes.PipeDirection]::InOut)
        try {
            $probeCli.Connect(250)
            $canPipe = $true
        } catch {
            $canPipe = $false
        } finally {
            $probeCli.Dispose()
            $null = $probeAsync.AsyncWaitHandle.WaitOne(500)
            $probePsSrv.Dispose()
        }

        if ($canPipe) {
            $pipeName = 'xq-mock-mihomo-' + [guid]::NewGuid().ToString('N')
            $pipeState = [hashtable]::Synchronized(@{ Selected = 'AUTO'; Error = $null })
            $pipeSrv = [powershell]::Create().AddScript({
                param($PipeName, $ExpectedSecret, $State)
                try {
                    for ($n = 0; $n -lt 5; $n++) {
                        $srv = [System.IO.Pipes.NamedPipeServerStream]::new($PipeName, [System.IO.Pipes.PipeDirection]::InOut, 1)
                        try {
                            $srv.WaitForConnection()
                            $ms = [IO.MemoryStream]::new()
                            $buf = [byte[]]::new(4096)
                            $headerEnd = -1; $contentLen = 0
                            while ($true) {
                                $r = $srv.Read($buf, 0, $buf.Length)
                                if ($r -le 0) { break }
                                $ms.Write($buf, 0, $r)
                                $all = $ms.ToArray()
                                if ($headerEnd -lt 0) {
                                    for ($k = 0; $k -le $all.Length - 4; $k++) {
                                        if ($all[$k] -eq 13 -and $all[$k+1] -eq 10 -and $all[$k+2] -eq 13 -and $all[$k+3] -eq 10) {
                                            $headerEnd = $k
                                            $hStr = [Text.Encoding]::ASCII.GetString($all, 0, $headerEnd)
                                            if ($hStr -match '(?i)Content-Length:\s*(\d+)') { $contentLen = [int]$Matches[1] }
                                            break
                                        }
                                    }
                                }
                                if ($headerEnd -ge 0 -and ($all.Length - ($headerEnd + 4)) -ge $contentLen) { break }
                            }
                            $bytes = $ms.ToArray()
                            $headText = [Text.Encoding]::ASCII.GetString($bytes, 0, $headerEnd)
                            $bodyText = if ($contentLen -gt 0) { [Text.Encoding]::UTF8.GetString($bytes, $headerEnd + 4, $contentLen) } else { '' }
                            $parts = (($headText -split "`r`n")[0]) -split ' '
                            $meth = $parts[0]; $path = $parts[1]
                            $usGrpEnc = [Uri]::EscapeDataString('美国出口')
                            if ($headText -notmatch ("(?i)Authorization:\s*Bearer\s+" + [regex]::Escape($ExpectedSecret))) {
                                $resp = "HTTP/1.0 401 Unauthorized`r`nConnection: close`r`n`r`n{`"message`":`"unauthorized`"}"
                            } elseif ($meth -eq 'GET' -and $path -eq "/proxies/$usGrpEnc") {
                                $resp = "HTTP/1.0 200 OK`r`nConnection: close`r`n`r`n{`"name`":`"美国出口`",`"now`":`"dmit`",`"all`":[`"dmit`",`"JP-VLESS+Reality`"]}"
                            } elseif ($meth -eq 'PUT' -and $path -eq "/proxies/$usGrpEnc") {
                                $State.Selected = [string](ConvertFrom-Json -InputObject $bodyText).name
                                $resp = "HTTP/1.0 204 No Content`r`nConnection: close`r`n`r`n"
                            } elseif ($meth -eq 'GET' -and $path -like "/group/$usGrpEnc/delay*") {
                                $resp = "HTTP/1.0 200 OK`r`nConnection: close`r`n`r`n{`"dmit`":142,`"JP-VLESS+Reality`":51}"
                            } else {
                                $resp = "HTTP/1.0 404 Not Found`r`nConnection: close`r`n`r`n{}"
                            }
                            $outBytes = [Text.Encoding]::UTF8.GetBytes($resp)
                            $srv.Write($outBytes, 0, $outBytes.Length)
                            $srv.Flush()
                        } finally { $srv.Dispose() }
                    }
                } catch { $State.Error = $_.Exception.Message }
            }).AddParameters(@{ PipeName = $pipeName; ExpectedSecret = $secretToken; State = $pipeState })
            $pipeAsync = $pipeSrv.BeginInvoke()
            try {
                Start-Sleep -Milliseconds 100
                $env:XQ_WINTUN_MIHOMO_ENDPOINT = "pipe://$pipeName"
                $env:XQ_WINTUN_MIHOMO_SECRET   = $secretToken
                $pipeOut = xq_wintun route set claude-us dmit 6>&1 | Out-String
                if ($pipeState.Selected -cne 'dmit' -or $pipeState.Error) {
                    throw "PowerShell Named Pipe route set failed: $pipeOut err=$($pipeState.Error)"
                }
                # Ensure Pipe FlushAsync/WriteAsync never leak Task<VoidTaskResult> into pipeline (which breaks route ping all)
                $pipePingOut = xq_wintun route ping all 6>&1 | Out-String
                if ($pipePingOut -notmatch 'JP-VLESS\+Reality' -or $pipePingOut -notmatch '51' -or $pipePingOut -match '\[X\]') {
                    throw "PowerShell Named Pipe route ping all failed (VoidTaskResult leak?): $pipePingOut"
                }
                # Call the API directly so the command's strict mode setting cannot mask a bodyless GET failure.
                $groupPath = '/proxies/' + [Uri]::EscapeDataString('美国出口')
                $group = Invoke-XqMihomoApi -Method GET -Path $groupPath
                & {
                    Set-StrictMode -Version Latest
                    $strictGroup = Invoke-XqMihomoApi -Method GET -Path $groupPath
                    if ($group.now -cne 'dmit' -or (ConvertTo-Json $strictGroup -Compress) -cne (ConvertTo-Json $group -Compress)) {
                        throw 'Strict mode changed the Named Pipe GET response'
                    }
                }
            } finally {
                $null = $pipeAsync.AsyncWaitHandle.WaitOne(3000)
                $pipeSrv.Dispose()
            }
        } else {
            Write-Output 'SKIP PowerShell Named Pipe loopback (AppContainer/sandbox isolates \\.\pipe\ namespace)'
        }

        # Verify shell -Route / -Port probes the route port (not default 3066) and honors region precedence
        & {
            $probedPorts = [System.Collections.Generic.List[int]]::new()
            $entered = [hashtable]::Synchronized(@{})
            $fakeLocal = Join-Path $routeTmp 'localapp'
            $fakeTunDir = Join-Path $fakeLocal 'xq-wintun'
            $fakeBaseExe = Join-Path $fakeTunDir 'xq-tun-run.exe'
            $fakeSlot17001 = Join-Path $fakeTunDir 'routes\xq-tun-run-17001.exe'
            $null = [IO.Directory]::CreateDirectory((Split-Path -Parent $fakeSlot17001))
            [IO.File]::WriteAllText($fakeBaseExe, 'base')
            [IO.File]::WriteAllText($fakeSlot17001, 'slot-exe')
            $fakeCfgFile = Join-Path $routeTmp 'shell-route-cfg.json'
            $fakeBaseObj = [ordered]@{
                bypassLan = $true
                proxies = @([ordered]@{
                    id = 'default'; enabled = $true; includeChildren = $true
                    appNames = @($fakeBaseExe); socks5ProxyEndpoint = '127.0.0.1:3066'
                    supportedProtocols = @('TCP', 'UDP'); supportedAddressFamilies = @('IPv4')
                })
            }
            $fakeMerged = Merge-XqProxiFyreRouteSlots -ConfigJson (ConvertTo-Json -InputObject $fakeBaseObj -Depth 6) -RoutesConfig $reloadedCfg -BaseLauncherPath $fakeBaseExe
            [IO.File]::WriteAllText($fakeCfgFile, $fakeMerged, [Text.UTF8Encoding]::new($false))
            $fakePfRes = Test-XqProxiFyreConfig -ConfigPath $fakeCfgFile -LauncherPath $fakeBaseExe
            if (-not $fakePfRes.Valid) { throw "Fake shell route config invalid: $($fakePfRes.Reason)" }
            & {
                Set-StrictMode -Version Latest
                $missingProxiesCfg = Join-Path $routeTmp 'strict-missing-proxies.json'
                [IO.File]::WriteAllText($missingProxiesCfg, '{"bypassLan":true}')
                $strictCheck = Test-XqProxiFyreConfig -ConfigPath $missingProxiesCfg -BeforeInstall
                if ($strictCheck.Valid -or $strictCheck.Reason -notmatch 'proxies') {
                    throw "Strict mode Test-XqProxiFyreConfig failed on missing proxies: $($strictCheck | ConvertTo-Json -Compress)"
                }
                $tmpDefaultSave = Join-Path $routeTmp 'strict-default-routes.json'
                Save-XqRoutesConfig -RoutesConfig (Get-XqDefaultRoutesConfig) -RoutesPath $tmpDefaultSave -DefaultOnly
                $savedEndpoint = $env:XQ_WINTUN_MIHOMO_ENDPOINT
                try {
                    $env:XQ_WINTUN_MIHOMO_ENDPOINT = ''
                    $offlineRoutesCfg = [pscustomobject]@{
                        controller = [pscustomobject]@{ clashVergeDataDir = (Join-Path $routeTmp 'no-such-cv'); httpUrl = ''; secret = '' }
                        routes = @()
                    }
                    $offlineTarget = [pscustomobject]@{ Mode = 'mihomo'; Host = '127.0.0.1'; Port = 17001; Group = '美国出口' }
                    if ((Get-XqRouteNode -Target $offlineTarget -RoutesConfig $offlineRoutesCfg) -cne '') {
                        throw 'Expected empty node label when controller is absent in strict mode'
                    }
                } finally {
                    $env:XQ_WINTUN_MIHOMO_ENDPOINT = $savedEndpoint
                    Remove-Item -LiteralPath $missingProxiesCfg, $tmpDefaultSave -Force -ErrorAction SilentlyContinue
                }
            }

            function Get-Service { [pscustomobject]@{ Status = 'Running'; StartType = 'Manual' } }
            function Get-XqServiceStartUtc { [datetime]::UtcNow.AddMinutes(5) }
            function Start-XqTrayIfAvailable {}
            function Test-XqProxiFyreConfig { $fakePfRes }
            function Test-XqSocks5Upstream {
                param($ProxyHost, $ProxyPort)
                $probedPorts.Add([int]$ProxyPort)
                [pscustomobject]@{ Socks5Tcp = $true; UdpAssociate = $true; RelayEndpoint = "${ProxyHost}:${ProxyPort}" }
            }
            function Enter-XqWinTunSubShell {
                param($LauncherPath, $ProxyHost, $ProxyPort, $NoEnv, $Region, $RouteName, $NodeLabel)
                $entered.Launcher = $LauncherPath
                $entered.Port = $ProxyPort
                $entered.Region = $Region
                $entered.RouteName = $RouteName
                $script:XqTrayShellCompleted = $true
            }
            $savedLocalApp = $env:LOCALAPPDATA
            $savedActive   = $env:XQ_WINTUN_ACTIVE
            $env:XQ_WINTUN_MIHOMO_ENDPOINT = ''
            try {
                $env:LOCALAPPDATA = $fakeLocal
                $env:XQ_WINTUN_ACTIVE = $null
                # Avoid contacting a real controller even if Clash Verge is running during these tests.
                function Invoke-XqMihomoApi { $null }
                # 子进程跟踪中断时，指定路由或端口同样不能启动
                & {
                    function logman.exe { $global:LASTEXITCODE = 0x80300002 }
                    function Start-Sleep {}
                    function Invoke-XqWinTunProcess { throw '跟踪中断后仍启动了程序' }
                    foreach ($cmdArgs in @('shell','-Route','claude-us'), @('shell','-Port','3066'), @('run','-Port','3066','pwsh.exe'), @('start','-Route','claude-us','pwsh.exe')) {
                        $out = xq_wintun @cmdArgs 6>&1 | Out-String
                        if ($out -notmatch '\[X\] 子进程跟踪已中断' -or $entered.Count) { throw "跟踪中断时 $($cmdArgs -join ' ') 应拒绝启动: $out" }
                    }
                }
                & {
                    function Resolve-XqMihomoController { 'stub' }
                    # The main exits 3066 and 4066 share the us slot's group. Only that group is unselected here,
                    # so a lookup of any other group name would let the session start.
                    $usGroupPath = '/proxies/' + [Uri]::EscapeDataString('美国出口')
                    function Invoke-XqMihomoApi { param($Path) [pscustomobject]@{ now = if ($Path -ceq $usGroupPath) { 'REJECT' } else { 'dmit' } } }
                    function Get-NetTCPConnection { [pscustomobject]@{ LocalAddress = '127.0.0.1'; OwningProcess = 456 } }
                    function Get-Process { [pscustomobject]@{ ProcessName = $listenerName } }
                    $script:XqTrayShellCompleted = $false
                    foreach ($verb in 'shell','run','start') {
                        $cmdArgs = @($verb, '-Route', 'claude-us')
                        if ($verb -ne 'shell') { $cmdArgs += 'pwsh.exe' }
                        $out = xq_wintun @cmdArgs 6>&1 | Out-String
                        if ($out -notmatch '\[X\].*REJECT' -or $entered.Count) { throw "Expected $verb to refuse REJECT: $out" }
                        $cmdArgs = @($verb)
                        if ($verb -ne 'shell') { $cmdArgs += 'pwsh.exe' }
                        foreach ($listenerName in 'verge-mihomo','verge-mihomo-alpha') {
                            $out = xq_wintun @cmdArgs 6>&1 | Out-String
                            if ($out -notmatch '\[X\].*美国出口.*REJECT' -or $entered.Count -or $script:XqTrayShellCompleted) {
                                throw "Main $verb should reject the unselected us group for $listenerName ($out)"
                            }
                        }
                    }
                    $listenerName = 'KaringService'
                    $out = xq_wintun shell -Port 3066 6>&1 | Out-String
                    if ($entered.Port -ne 3066 -or $entered.RouteName -or !$script:XqTrayShellCompleted) {
                        throw "Karing should ignore unrelated Mihomo group: $out"
                    }
                    $entered.Clear()
                    $listenerName = 'mihomo'
                    & {
                        # -US defers reading routes.json to the optional lookup. A missing or corrupt routes.json must not hide REJECT.
                        function Get-Content { '{"routes":[{"name":"us","port":17001,"mode":"mihomo","group":"美国出口"}]}' }
                        Set-StrictMode -Version Latest
                        $out = xq_wintun shell -US 6>&1 | Out-String
                        if ($out -notmatch '\[X\].*美国出口.*REJECT' -or $entered.Count -or $script:XqTrayShellCompleted) {
                            throw "Strict mode bypassed the unselected group check in shell: $out"
                        }
                        function Get-Content { '{ broken routes json' }
                        $corruptOut = xq_wintun shell -US 6>&1 | Out-String
                        if ($corruptOut -notmatch '\[X\].*美国出口.*REJECT' -or $entered.Count) {
                            throw "Corrupt routes.json bypassed main exit REJECT check in shell -US: $corruptOut"
                        }
                    }
                    $probedPorts.Clear()
                    $mainTarget = [pscustomobject]@{ Mode = 'default'; Host = '127.0.0.1'; Port = 4066; Group = '' }
                    Set-StrictMode -Version Latest
                    $noSlotCfg = [pscustomobject]@{ routes = @() }
                    $fallbackErr = try { $null = Get-XqRouteNode -Target $mainTarget -RoutesConfig $noSlotCfg; '' } catch { $_.Exception.Message }
                    if ($fallbackErr -notmatch '美国出口.*REJECT') { throw "Main exit should fall back to 美国出口 without slot 17001: '$fallbackErr'" }

                    # The main exits follow the group configured for slot 17001, whatever it is named.
                    $usGroupPath = '/proxies/my-us'
                    $customCfg = [pscustomobject]@{ routes = @(
                        [pscustomobject]@{ name = 'us'; port = 17002; mode = 'mihomo'; group = 'other' }
                        [pscustomobject]@{ name = 'work'; port = 17001; mode = 'mihomo'; group = 'my-us' }
                    ) }
                    $customErr = try { $null = Get-XqRouteNode -Target $mainTarget -RoutesConfig $customCfg; '' } catch { $_.Exception.Message }
                    if ($customErr -notmatch 'my-us.*REJECT') { throw "Main exit should check the group of slot 17001: '$customErr'" }
                    Write-Output 'PASS reject unselected Mihomo routes in shell/run/start'
                }
                # Direct call using test route alias 'claude-us' (port 17001, default region SG)
                $shellOut1 = xq_wintun shell -Route claude-us 6>&1 | Out-String
                if ($probedPorts.Count -ne 1 -or $probedPorts[0] -ne 17001 -or $entered.Port -ne 17001 -or $entered.Region -cne 'SG' -or $entered.RouteName -cne 'claude-us') {
                    throw "shell -Route did not target slot 17001/SG: ports=$($probedPorts -join ',') entered=$($entered | ConvertTo-Json -Compress) out=$shellOut1"
                }
                # -NoRegion must clear the route's default region
                $null = xq_wintun shell -Route claude-us -NoRegion 6>&1
                if ($entered.Region -cne '') { throw "shell -Route -NoRegion did not suppress default region: '$($entered.Region)'" }
                # Explicit -US must override route's default region SG
                $null = xq_wintun shell -Port 17001 -US 6>&1
                if ($entered.Region -cne 'US') { throw "shell -Port 17001 -US did not override default region: '$($entered.Region)'" }
                # defaultRoute: plain `xq_wintun shell` routes to defaultRoute + its default region; explicit -JP does NOT hijack; alias rename updates defaultRoute
                $null = xq_wintun route default claude-us 6>&1
                $probedPorts.Clear()
                $null = xq_wintun shell 6>&1
                if ($probedPorts.Count -ne 1 -or $probedPorts[0] -ne 17001 -or $entered.Port -ne 17001 -or $entered.RouteName -cne 'claude-us' -or $entered.Region -cne 'SG') {
                    throw "Plain shell did not honor defaultRoute=claude-us: ports=$($probedPorts -join ',') entered=$($entered | ConvertTo-Json -Compress)"
                }
                $null = xq_wintun shell -NoRegion 6>&1
                if ($entered.Port -ne 17001 -or $entered.RouteName -cne 'claude-us' -or $entered.Region -cne '') {
                    throw "Plain shell -NoRegion should keep defaultRoute port while suppressing region"
                }
                $probedPorts.Clear()
                $null = xq_wintun shell -JP 6>&1
                if ($probedPorts.Count -ne 1 -or $probedPorts[0] -ne 3066 -or $entered.Port -ne 3066 -or $entered.Region -cne 'JP') {
                    throw "Explicit region -JP should not be hijacked by defaultRoute: ports=$($probedPorts -join ',') entered=$($entered | ConvertTo-Json -Compress)"
                }
                $null = xq_wintun route alias claude-us claude-us2 6>&1
                if ((Get-XqRoutesConfig).defaultRoute -cne 'claude-us2') {
                    throw "Renaming defaultRoute alias did not update defaultRoute"
                }
                $null = xq_wintun route alias claude-us2 claude-us 6>&1
                $null = xq_wintun route default none 6>&1
                if ((Get-XqRoutesConfig).defaultRoute -cne '') {
                    throw "route default none did not clear defaultRoute"
                }
                # Conflicting -Route and -Port must be rejected
                $conflictOut = xq_wintun shell -Route claude-us -Port 17002 6>&1 | Out-String
                if ($conflictOut -notmatch '互斥') { throw "Expected mutual exclusion error for -Route + -Port, got: $conflictOut" }
                # Blank or whitespace -Route must fail closed (never silently fall back to default 3066)
                $blankRouteOut = xq_wintun shell -Route '' 6>&1 | Out-String
                $wsRouteOut = xq_wintun run -Route '   ' cmd.exe /c echo 6>&1 | Out-String
                if ($blankRouteOut -notmatch '\[X\]' -or $wsRouteOut -notmatch '\[X\]') {
                    throw "Blank/whitespace -Route did not fail closed: blank=$blankRouteOut ws=$wsRouteOut"
                }
                # Nested run -Route inside an active [TUN] tree must fail closed
                $env:XQ_WINTUN_ACTIVE = '1'
                $nestedRunOut = xq_wintun run -Route claude-us cmd.exe /c echo 6>&1 | Out-String
                if ($nestedRunOut -notmatch '\[X\].*嵌套') {
                    throw "Nested run -Route inside active [TUN] must be refused: $nestedRunOut"
                }

                # Nested plain run/shell inside a custom slot [TUN:claude-us] (17001) must KEEP slot 17001 (never fall back to 3066)
                $savedRouteEnv = $env:XQ_WINTUN_ROUTE
                $savedPortEnv  = $env:XQ_WINTUN_PORT
                try {
                    $env:XQ_WINTUN_ACTIVE = '1'
                    $env:XQ_WINTUN_ROUTE  = 'claude-us'
                    $env:XQ_WINTUN_PORT   = '17001'
                    $probedPorts.Clear()
                    $nestedShellOut = xq_wintun shell 6>&1 | Out-String
                    if ($probedPorts.Count -ne 1 -or $probedPorts[0] -ne 17001 -or $nestedShellOut -notmatch '\[OK\].*TUN:claude-us') {
                        throw "Nested plain shell in slot session did not probe slot 17001: ports=$($probedPorts -join ',') out=$nestedShellOut"
                    }
                    # Verify plain `xq_wintun run` inside slot session picks slot launcher xq-tun-run-17001.exe and probes 17001
                    $invokedLaunchers = [System.Collections.Generic.List[string]]::new()
                    function Invoke-XqWinTunProcess {
                        param([scriptblock]$Command, [bool]$NoEnv, [hashtable]$Overrides = @{})
                        $invokedLaunchers.Add([string]$chosenLauncher)
                    }
                    $probedPorts.Clear()
                    $null = xq_wintun run cmd.exe /c echo 6>&1
                    if ($probedPorts.Count -ne 1 -or $probedPorts[0] -ne 17001 -or $invokedLaunchers.Count -ne 1 -or $invokedLaunchers[0] -ine $fakeSlot17001) {
                        throw "Nested plain run in slot session drifted from 17001: ports=$($probedPorts -join ',') launchers=$($invokedLaunchers -join ',')"
                    }
                    foreach ($mode in 'run','start') {
                        $switchOut = xq_wintun $mode -Port 3066 cmd.exe /c echo 6>&1 | Out-String
                        if ($switchOut -notmatch '\[X\].*嵌套' -or $invokedLaunchers.Count -ne 1) {
                            throw "Nested $mode -Port 3066 should reject switching to the base launcher: $switchOut"
                        }
                    }
                    & {
                        function Resolve-XqMihomoController { 'stub' }
                        function Invoke-XqMihomoApi { [pscustomobject]@{ now = 'REJECT' } }
                        $env:XQ_WINTUN_ROUTE = 'old-alias'
                        foreach ($mode in 'run','start') {
                            $out = xq_wintun $mode cmd.exe /c echo 6>&1 | Out-String
                            if ($out -notmatch '\[X\].*美国出口.*REJECT' -or $invokedLaunchers.Count -ne 1) {
                                throw "Inherited $mode should validate the current group by port: $out"
                            }
                        }
                        $env:XQ_WINTUN_ROUTE = 'claude-us'
                    }
                    # If slot launcher is missing while inside slot session, fail closed instead of silently switching to 3066
                    [IO.File]::Delete($fakeSlot17001)
                    try {
                        $missingSlotOut = xq_wintun run cmd.exe /c echo 6>&1 | Out-String
                        $missingSlotShellOut = xq_wintun shell 6>&1 | Out-String
                        if ($missingSlotOut -notmatch '\[X\].*拒绝回落' -or $missingSlotShellOut -notmatch '\[X\].*槽位') {
                            throw "Missing slot launcher inside slot session did not fail closed: run=$missingSlotOut shell=$missingSlotShellOut"
                        }
                    } finally {
                        [IO.File]::WriteAllText($fakeSlot17001, 'slot-exe')
                    }
                    # Same-port custom rule whose appNames does NOT contain xq-tun-run-17001.exe must also fail closed for run/shell/status -Verify
                    & {
                        $hijackPfRes = [pscustomobject]@{
                            Valid           = $true
                            Reason          = 'OK'
                            Host            = '127.0.0.1'
                            Port            = 3066
                            Endpoint        = '127.0.0.1:3066'
                            AddressFamilies = 'IPv4'
                            DnsMode         = 'Direct'
                            AppCount        = 1
                            RuleCount       = 2
                            Rules           = @(
                                [pscustomobject]@{ Index = 0; Id = 'default';   Host = '127.0.0.1'; Port = 3066;  Endpoint = '127.0.0.1:3066';  AppNames = @($fakeBaseExe);        AddressFamilies = 'IPv4' }
                                [pscustomobject]@{ Index = 1; Id = 'other-app'; Host = '127.0.0.1'; Port = 17001; Endpoint = '127.0.0.1:17001'; AppNames = @('other-custom.exe'); AddressFamilies = 'IPv4' }
                            )
                            ConfigWriteUtc  = $null
                        }
                        function Test-XqProxiFyreConfig { $hijackPfRes }
                        $hRun = xq_wintun run cmd.exe /c echo 6>&1 | Out-String
                        $hShell = xq_wintun shell 6>&1 | Out-String
                        $hVerify = xq_wintun status -Verify 6>&1 | Out-String
                        if ($hRun -notmatch '\[X\].*缺少绑定' -or $hShell -notmatch '\[X\].*已失效' -or $hVerify -notmatch '端到端保护自检\s*:\s*FAIL.*规则或启动壳缺失') {
                            throw "Same-port rule without slot launcher was not rejected: run=$hRun shell=$hShell verify=$hVerify"
                        }
                    }
                    # Verify route ping for direct mode (v2rayn) uses Test-XqSocks5Upstream without Mihomo
                    $probedPorts.Clear()
                    $pingDirectOut = xq_wintun route ping v2rayn 6>&1 | Out-String
                    if ($probedPorts.Count -ne 1 -or $probedPorts[0] -ne 16880 -or $pingDirectOut -notmatch '\[OK\].*混合端口') {
                        throw "route ping v2rayn did not probe mixed port 16880: ports=$($probedPorts -join ',') out=$pingDirectOut"
                    }
                    # Verify status -Verify end-to-end check (both PASS in slot session and FAIL on mismatch)
                    $e2eCalls = [System.Collections.Generic.List[string]]::new()
                    $testSessionIp = '203.0.113.42'
                    $testUpstreamIp = '203.0.113.42'
                    function Get-XqProbeIp {
                        param($CurlPath, $ProxyUrl, $LauncherPath, $TimeoutSec)
                        if (![IO.Path]::IsPathFullyQualified($CurlPath)) { throw "Unresolved curl path: $CurlPath" }
                        if ($ProxyUrl) { $e2eCalls.Add($ProxyUrl); return $testUpstreamIp }
                        if ($LauncherPath) { throw 'Verify started a second launcher inside the slot' }
                        $e2eCalls.Add('session')
                        $testSessionIp
                    }
                    $verifyPassOut = xq_wintun status -Verify 6>&1 | Out-String
                    if ($verifyPassOut -notmatch '端到端保护自检\s*:\s*PASS.*当前会话新子进程.*203\.0\.\*\.\*' -or
                        ($e2eCalls -join ',') -ne 'socks5://127.0.0.1:17001,session') {
                        throw "status -Verify PASS failed in slot session: calls=$($e2eCalls -join ',') out=$verifyPassOut"
                    }
                    $testSessionIp = '198.51.100.7'
                    $verifyFailOut = xq_wintun status -Verify 6>&1 | Out-String
                    if ($verifyFailOut -notmatch '端到端保护自检\s*:\s*FAIL.*198\.51\.\*\.\*.*203\.0\.\*\.\*') {
                        throw "status -Verify did not flag IP mismatch (ETW/rule failure): $verifyFailOut"
                    }
                    $testUpstreamIp = '2001:0db8:0:0:0:0:0:42'
                    $testSessionIp = '2001:db8::42'
                    $e2eCalls.Clear()
                    $verifyIpv6Out = xq_wintun status -Verify 6>&1 | Out-String
                    if ($verifyIpv6Out -notmatch '端到端保护自检\s*:\s*PASS.*2001:db8:\* \(IPv6\)' -or
                        $verifyIpv6Out -match '2001:0db8:0:0:0:0:0:42' -or
                        ($e2eCalls -join ',') -ne 'socks5://127.0.0.1:17001,session') {
                        throw "status -Verify IPv6 出口未通过或未脱敏: $verifyIpv6Out"
                    }
                    # A main session records the port from launch, even after reloading another main port.
                    $env:XQ_WINTUN_ROUTE = $null
                    $env:XQ_WINTUN_PORT = '7897'
                    $testSessionIp = '203.0.113.42'
                    $e2eCalls.Clear()
                    $probedPorts.Clear()
                    $invokedLaunchers.Clear()
                    $oldMain = xq_wintun shell 6>&1 | Out-String
                    $null = xq_wintun run cmd.exe /c echo 6>&1
                    $oldVerify = xq_wintun status -Verify 6>&1 | Out-String
                    if ($oldMain -notmatch '\[OK\]' -or ($probedPorts -join ',') -ne '3066,3066,3066' -or
                        ($invokedLaunchers -join ',') -ine $fakeBaseExe -or ($e2eCalls -join ',') -ne 'socks5://127.0.0.1:3066,session') {
                        throw "Main session tried to resolve old port as a slot: $oldMain $oldVerify"
                    }
                    Write-Output 'PASS inherited route group checks and old main port after service reload'
                } finally {
                    $env:XQ_WINTUN_ROUTE = $savedRouteEnv
                    $env:XQ_WINTUN_PORT  = $savedPortEnv
                }

                $minimalFile = Join-Path $routeTmp 'controller-only.json'
                [IO.File]::WriteAllText($minimalFile, '{"controller":{"httpUrl":"http://127.0.0.1:9097"}}')
                $minimal = Get-XqRoutesConfig -RoutesPath $minimalFile
                if ($minimal.controller.httpUrl -ne 'http://127.0.0.1:9097' -or $minimal.routes.Count -ne (Get-XqDefaultRoutesConfig).routes.Count) {
                    throw 'controller-only routes.json should keep its controller and use default slots'
                }
                $minimal.defaultRoute = 'us'
                Save-XqRoutesConfig -RoutesConfig $minimal -RoutesPath $minimalFile -DefaultOnly
                if ((Get-XqRoutesConfig -RoutesPath $minimalFile).defaultRoute -cne 'us' -or
                    (Get-Content -LiteralPath $minimalFile -Raw | ConvertFrom-Json).PSObject.Properties['routes']) {
                    throw 'Saving the default route expanded the controller-only configuration or lost the route'
                }
                # Structural validation in Get-XqRoutesConfig: invalid/corrupt routes.json must throw, never silently reset to default
                foreach ($badDoc in @('[1,2]', '{"version":1}', '{"version":1,"routes":[]}', '{"version":1,"routes":[{"name":"us","port":17001},{"name":"US","port":17002}]}', '{"version":1,"routes":[{"name":"us","port":17001},{"name":"sg","port":17001}]}', '{"version":1,"routes":[{"name":"bad;name","port":17001}]}')) {
                    $badRoutesFile = Join-Path $routeTmp ("bad-routes-" + [guid]::NewGuid().ToString('N') + '.json')
                    [IO.File]::WriteAllText($badRoutesFile, $badDoc, [Text.UTF8Encoding]::new($false))
                    $threw = $false
                    try { $null = Get-XqRoutesConfig -RoutesPath $badRoutesFile } catch { $threw = $true }
                    if (-not $threw) { throw "Get-XqRoutesConfig silently accepted invalid structure: $badDoc" }
                }

                # Sync-XqProxiFyreRoutes must use -EncodedCommand (zero .ps1 in %TEMP%), handle Unicode curly quotes in path, and pin both staged + original SHA-256 hashes
                & {
                    $syncDir = Join-Path $routeTmp ("sync-pin O'Brien $([char]0x2018)q$([char]0x2019)")
                    $null = [IO.Directory]::CreateDirectory($syncDir)
                    $syncCfg = Join-Path $syncDir 'app-config.json'
                    [IO.File]::WriteAllText($syncCfg, (ConvertTo-Json -InputObject $fakeBaseObj -Depth 6), [Text.UTF8Encoding]::new($false))
                    $capturedArgs = $null
                    $tamperMode = 'staged'
                    $testLock = 'Local\XqWinTunConfigTest_' + [guid]::NewGuid().ToString('N')
                    function Get-XqTestSyncCommand([string]$Command) {
                        $sharedLock = 'Global\XqWinTunConfig_v1'
                        if (-not $Command.Contains($sharedLock)) { throw 'Missing shared sync-pf lock' }
                        $Command.Replace($sharedLock, $testLock)
                    }
                    function Start-Process {
                        param($FilePath, $ArgumentList, $Verb, $WindowStyle, [switch]$Wait, [switch]$PassThru)
                        $capturedArgs = @($ArgumentList)
                        $encIdx = $capturedArgs.IndexOf('-EncodedCommand')
                        if ($encIdx -lt 0 -or $capturedArgs -contains '-File') {
                            throw "Sync-XqProxiFyreRoutes must use -EncodedCommand without -File: $($capturedArgs -join ' ')"
                        }
                        $decoded = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($capturedArgs[$encIdx + 1]))
                        if ($decoded -match '\$Src\s*=\s*''((?:[^'']|'''')+)''') {
                            $srcFile = $Matches[1].Replace("''", "'")
                            if ($tamperMode -eq 'staged') {
                                [IO.File]::AppendAllText($srcFile, ' ')
                            } elseif ($tamperMode -eq 'orig') {
                                [IO.File]::AppendAllText($syncCfg, ' ')
                            }
                        }
                        # A broken hash check must still never reach a real service in the child.
                        $guard = "function Get-Service { throw 'unexpected service lookup' } function Restart-Service { throw 'unexpected restart' }" + [Environment]::NewLine
                        $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($guard + (Get-XqTestSyncCommand $decoded)))
                        $p = Microsoft.PowerShell.Management\Start-Process -FilePath "$PSHOME\pwsh.exe" -WindowStyle Hidden -Wait -PassThru -ArgumentList '-NoProfile', '-NonInteractive', '-EncodedCommand', $encoded
                        return $p
                    }
                    $isAdminNow = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
                    if (-not $isAdminNow) {
                        $threwStaged = $false
                        try { Sync-XqProxiFyreRoutes -ConfigPath $syncCfg -BaseLauncherPath $fakeBaseExe -RoutesPath $routesFile 6>$null }
                        catch { $threwStaged = $_.Exception.Message -match 'SHA-256' }
                        if (-not $threwStaged) { throw 'Sync-XqProxiFyreRoutes did not block tampered staged JSON (or failed curly-quote parsing)' }
                        $tamperMode = 'orig'
                        $threwOrig = $false
                        try { Sync-XqProxiFyreRoutes -ConfigPath $syncCfg -BaseLauncherPath $fakeBaseExe -RoutesPath $routesFile 6>$null }
                        catch { $threwOrig = $_.Exception.Message -match '已被其他程序修改' }
                        if (-not $threwOrig) { throw 'Sync-XqProxiFyreRoutes did not block concurrent edit to app-config.json' }
                    } else {
                        Write-Output 'SKIP sync-pf staged and original tamper checks (running as administrator bypasses the UAC child)'
                    }
                    # Execute the same admin payload locally against a fake service, including after a failed recovery.
                    $before = [IO.File]::ReadAllText($syncCfg)
                    [IO.File]::WriteAllText("$syncCfg.bak", 'prior backup')
                    $state = @{ Attempts = 0; Failures = 2 }
                    function Invoke-XqWinTunAdmin { param($Command) & ([scriptblock]::Create((Get-XqTestSyncCommand $Command))) }
                    function Get-Service {
                        $service = [pscustomobject]@{ Status = 'Running' }
                        $service | Add-Member -MemberType ScriptMethod -Name Refresh -Value {}
                        $service | Add-Member -MemberType ScriptMethod -Name WaitForStatus -Value {}
                        $service
                    }
                    function Restart-Service {
                        $state.Attempts++
                        if ($state.Attempts -le $state.Failures) { throw 'simulated service failure' }
                    }
                    foreach ($failures in 2, 1, 0) {
                        $state.Attempts = 0
                        $state.Failures = $failures
                        $err = ''
                        try { Sync-XqProxiFyreRoutes -ConfigPath $syncCfg -BaseLauncherPath $fakeBaseExe -RoutesPath $routesFile 6>$null }
                        catch { $err = $_.Exception.Message }
                        if ($failures -eq 2 -and $err -notmatch '服务恢复失败' -or
                            $failures -eq 1 -and $err -notmatch '已恢复原配置和原服务状态' -or
                            $failures -eq 0 -and $err) { throw "Unexpected sync-pf result after $failures failures: $err" }
                        $expectedBackup = if ($failures) { 'prior backup' } else { $before }
                        if ([IO.File]::ReadAllText("$syncCfg.bak") -cne $expectedBackup -or
                            [IO.Directory]::GetFiles($syncDir, '*.rollback').Length -ne 0 -or
                            ([IO.File]::ReadAllText($syncCfg) -ceq $before) -ne ($failures -gt 0)) {
                            throw "Wrong sync-pf backup or rollback after $failures failures"
                        }
                    }
                    Write-Output 'PASS sync-pf rollback, failed recovery, retry and backup preservation'
                }

                # Verify status -Verify Tab completion
                $statusComp = [System.Management.Automation.CommandCompletion]::CompleteInput('xq_wintun status -', 18, $null).CompletionMatches | ForEach-Object { $_.CompletionText }
                if ($statusComp -notcontains '-Verify') {
                    throw "Tab completion missing -Verify for status: $($statusComp -join ',')"
                }

                # Exercise uninstall.ps1 behavior with isolated LOCALAPPDATA/ProgramFiles: failed elevation must NOT delete local files, and locked local file must fail loudly (not print [OK])
                & {
                    $unTmp = Join-Path $routeTmp 'uninstall-test'
                    $unLocal = Join-Path $unTmp 'Local'
                    $unPf = Join-Path $unTmp 'ProgramFiles'
                    $unTunDir = Join-Path $unLocal 'xq-wintun'
                    $null = [IO.Directory]::CreateDirectory($unTunDir)
                    $null = [IO.Directory]::CreateDirectory($unPf)
                    $unLauncher = Join-Path $unTunDir 'xq-tun-run.exe'
                    $unRoutes = Join-Path $unTunDir 'routes.json'
                    [IO.File]::WriteAllText($unLauncher, 'bin')
                    [IO.File]::WriteAllText($unRoutes, '{"version":1}')
                    $unScript = Join-Path $PSScriptRoot '..\WIKI\WIN_PROXIFYRE\scripts\uninstall.ps1'
                    $savedUnLocal = $env:LOCALAPPDATA
                    $savedUnPf = $env:ProgramFiles
                    $isAdminNow = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
                    try {
                        $env:LOCALAPPDATA = $unLocal
                        $env:ProgramFiles = $unPf
                        if (-not $isAdminNow) {
                            $mockElevExit = 1
                            function Start-Process {
                                param($FilePath, $ArgumentList, $Verb, [switch]$Wait, [switch]$PassThru)
                                $argsArr = @($ArgumentList)
                                if ($argsArr -notcontains '-EncodedCommand' -or $argsArr -contains '-File') {
                                    throw "uninstall.ps1 must elevate via -EncodedCommand without -File: $($argsArr -join ' ')"
                                }
                                [pscustomobject]@{ ExitCode = $mockElevExit }
                            }
                            $elevFailed = $false
                            try { & $unScript 6>$null } catch { $elevFailed = $true }
                            if (-not $elevFailed -or -not (Test-Path -LiteralPath $unLauncher)) {
                                throw 'uninstall.ps1 deleted local artifacts or failed silently when elevation failed'
                            }
                            # When elevation succeeds but a local file is locked, uninstall.ps1 must fail loudly and preserve routes.json
                            $mockElevExit = 0
                            $lockStream = [IO.File]::Open($unLauncher, 'Open', 'Read', 'None')
                            try {
                                $lockFailed = $false
                                try { & $unScript 6>$null } catch { $lockFailed = $true }
                                if (-not $lockFailed -or -not (Test-Path -LiteralPath $unRoutes)) {
                                    throw 'uninstall.ps1 swallowed local deletion error or deleted routes.json'
                                }
                            } finally { $lockStream.Dispose() }
                            # Once unlocked, default uninstall succeeds while preserving routes.json
                            & $unScript 6>$null
                            if ((Test-Path -LiteralPath $unLauncher) -or -not (Test-Path -LiteralPath $unRoutes)) {
                                throw 'uninstall.ps1 did not clean launcher or failed to preserve routes.json'
                            }
                        } else {
                            Write-Output 'SKIP uninstall elevation and local cleanup checks (running as administrator bypasses the fake UAC child)'
                        }
                    } finally {
                        $env:LOCALAPPDATA = $savedUnLocal
                        $env:ProgramFiles = $savedUnPf
                    }
                }
                $verifySrc = [IO.File]::ReadAllText((Join-Path $PSScriptRoot '..\WIKI\WIN_PROXIFYRE\scripts\verify.ps1'), [Text.UTF8Encoding]::new($false))
                if ($verifySrc -notmatch 'xq-tun-run\(\?:-\\d\+\)\?\\\.exe' -or $verifySrc -notmatch 'Get-NetAdapter' -or $verifySrc -notmatch 'visitedPids') {
                    throw 'verify.ps1 must guard slot launchers, prevent PID loops, and filter virtual adapters for gateway'
                }

                # Profile template: the rule group is named default, every listener names a group that exists, and
                # the reserved main exits 3066/4066 (commented out) use the same group as the us slot on 17001.
                $tplPath = Join-Path $PSScriptRoot '..\WIKI\WIN_PROXIFYRE\mihomo\mihomo-profile.template.yaml'
                $tplSection = ''
                $tplGroups = @()
                $tplFirstRule = $null
                $tplMatch = @()
                $tplListeners = @()
                $tplListener = $null
                foreach ($tplLine in [IO.File]::ReadAllLines($tplPath)) {
                    if ($tplLine -match '^([\w-]+):') { $tplSection = $Matches[1]; continue }
                    if ($tplSection -ceq 'proxy-groups' -and $tplLine -cmatch '^  -\s+name:\s*(.+)$') {
                        $tplGroups += ConvertFrom-XqYamlScalar $Matches[1]
                    } elseif ($tplSection -ceq 'rules' -and $tplLine -match '^\s+-\s(.*)$') {
                        $tplFirstRule ??= $Matches[1]
                        $tplRule = ConvertFrom-XqYamlScalar $Matches[1]
                        # Check each condition separately so a sibling's no-resolve cannot mask a missing flag.
                        foreach ($tplCondition in $tplRule -split '[()]') {
                            if ($tplCondition -match '^\s*(IP-CIDR6?|IP-ASN|GEOIP|IP-SUFFIX)\s*,' -and
                                $tplCondition -cnotmatch ',\s*no-resolve\s*(,|$)') {
                                throw "Missing no-resolve in profile condition: $tplCondition"
                            }
                        }
                        if ($tplRule -cmatch '^MATCH,\s*(.+)$') { $tplMatch += ConvertFrom-XqYamlScalar $Matches[1] }
                        $tplRuleNoResolve = $tplRule -replace ',\s*no-resolve\s*$', ''
                        if ($tplRuleNoResolve -cmatch ',([^,()]+)$') {
                            $tplTarget = ConvertFrom-XqYamlScalar $Matches[1]
                            if ($tplTarget -cnotin (@('DIRECT','REJECT','REJECT-DROP','PASS') + $tplGroups)) {
                                throw "Unknown target group '$tplTarget' in profile rule: $tplRule"
                            }
                        }
                    } elseif ($tplSection -ceq 'listeners') {
                        # Only a commented list item can take its fields from comments.
                        $tplComment = $tplLine -match '^\s*#'
                        $tplEntry = $tplLine -replace '^\s*#?\s*', ''
                        if ($tplEntry -match '^-\s+(.+)$') {
                            $tplReserved = $tplComment
                            $tplListener = @{}
                            $tplListeners += $tplListener
                            $tplEntry = $Matches[1]
                        }
                        if ($null -eq $tplListener -or ($tplComment -and !$tplReserved)) { continue }
                        if ($tplEntry -cmatch '^(proxy|port|listen|type):\s*(.*)$') {
                            $tplKey = $Matches[1]
                            if ($tplReserved -and !$tplComment) { throw "Active field in commented listener: $tplEntry in $($tplListener | ConvertTo-Json -Compress)" }
                            if ($tplListener.ContainsKey($tplKey)) { throw "Duplicate listener field: $tplEntry in $($tplListener | ConvertTo-Json -Compress)" }
                            $tplListener[$tplKey] = ConvertFrom-XqYamlScalar $Matches[2]
                        }
                    }
                }
                if ($tplFirstRule -cne 'AND,((NOT,((SRC-IP-CIDR,127.0.0.0/8))),(NOT,((SRC-IP-CIDR,::1/128))),(OR,((IP-CIDR,127.0.0.0/8,no-resolve),(IP-CIDR,0.0.0.0/8,no-resolve),(IP-CIDR6,::1/128,no-resolve),(IP-CIDR6,::/128,no-resolve),(IP-CIDR6,::ffff:127.0.0.0/104,no-resolve),(DOMAIN,localhost),(DOMAIN-SUFFIX,localhost)))),REJECT') {
                    throw "Unexpected first profile rule: $tplFirstRule"
                }
                $tplBound = @{}
                foreach ($tplListener in $tplListeners) {
                    if ($tplListener.port -notmatch '^\d+$' -or $tplBound.ContainsKey($tplListener.port) -or $tplListener.proxy -cnotin $tplGroups) {
                        throw "Invalid or duplicate listener: $($tplListener | ConvertTo-Json -Compress) groups=$($tplGroups -join ',')"
                    }
                    $tplBound[$tplListener.port] = $tplListener
                }
                $tplLocal = $tplBound['3066']
                $tplLan = $tplBound['4066']
                $tplUs = $tplBound['17001'].proxy
                if ($tplGroups -cnotcontains 'default' -or $tplMatch.Count -ne 1 -or $tplMatch[0] -cne 'default' -or
                    $tplBound.Count -ne 9 -or $tplUs -cne '美国出口' -or
                    $tplLocal.type -cne 'mixed' -or $tplLocal.listen -cne '127.0.0.1' -or $tplLocal.proxy -cne $tplUs -or
                    $tplLan.type -cne 'mixed' -or $tplLan.listen -cne '0.0.0.0' -or $tplLan.proxy -cne $tplUs) {
                    throw "Profile template mismatch: groups=$($tplGroups -join ',') match=$tplMatch listeners=$($tplListeners | ConvertTo-Json -Compress)"
                }

                # YAML scalar & controller normalization: empty secret newline must NOT swallow next line
                $yamlDir = Join-Path $routeTmp 'cv-yaml-test'
                $null = [IO.Directory]::CreateDirectory($yamlDir)
                [IO.File]::WriteAllText((Join-Path $yamlDir 'clash-verge.yaml'), "secret:`r`nmode: rule`r`nexternal-controller: :9097`r`nexternal-controller-pipe: `"\\\\.\\pipe\\escaped-pipe`" # trailing`r`n", [Text.UTF8Encoding]::new($false))
                $env:XQ_WINTUN_MIHOMO_ENDPOINT = ''
                $yamlCtrl = Resolve-XqMihomoController -RoutesConfig ([pscustomobject]@{ controller = [pscustomobject]@{ clashVergeDataDir = $yamlDir; httpUrl = ''; secret = '' } })
                if (-not $yamlCtrl -or $yamlCtrl.Transport -ne 'Pipe' -or $yamlCtrl.PipeName -cne 'escaped-pipe' -or $yamlCtrl.Secret -cne '') {
                    throw "YAML controller parsing failed on empty secret/escaped pipe: $($yamlCtrl | ConvertTo-Json -Compress)"
                }
                [IO.File]::WriteAllText((Join-Path $yamlDir 'clash-verge.yaml'), "secret: null`r`nexternal-controller: 0.0.0.0:9097`r`n", [Text.UTF8Encoding]::new($false))
                $yamlHttp = Resolve-XqMihomoController -RoutesConfig ([pscustomobject]@{ controller = [pscustomobject]@{ clashVergeDataDir = $yamlDir; httpUrl = ''; secret = '' } })
                if (-not $yamlHttp -or $yamlHttp.Transport -ne 'Http' -or $yamlHttp.BaseUrl -cne 'http://127.0.0.1:9097' -or $yamlHttp.Secret -cne '') {
                    throw "YAML HTTP controller normalization failed: $($yamlHttp | ConvertTo-Json -Compress)"
                }
                $env:XQ_WINTUN_MIHOMO_ENDPOINT = '127.0.0.1:9097'
                $envCtrl = Resolve-XqMihomoController -RoutesConfig $reloadedCfg
                if (-not $envCtrl -or $envCtrl.BaseUrl -cne 'http://127.0.0.1:9097') {
                    throw "Env bare host:port did not prepend http://: $($envCtrl | ConvertTo-Json -Compress)"
                }
                if ((Format-XqControllerHttpUrl 'http://0.0.0.0:9097') -cne 'http://127.0.0.1:9097' -or
                    (Format-XqControllerHttpUrl 'https://0.0.0.0:9097') -cne 'https://127.0.0.1:9097') {
                    throw "Format-XqControllerHttpUrl failed on scheme+0.0.0.0:port"
                }
            } finally {
                $env:LOCALAPPDATA = $savedLocalApp
                $env:XQ_WINTUN_ACTIVE = $savedActive
            }
        }
    } finally {
        $env:XQ_WINTUN_ROUTES_FILE    = $savedRoutesFile
        Remove-Item -LiteralPath $routeTmp -Recurse -Force -ErrorAction SilentlyContinue
    }
    Write-Output 'PASS multi-route slot merge, target resolution, Mihomo Named Pipe IPC and shell -Route/-Port'
}
} finally {
    foreach ($name in $suiteEnv.Keys) {
        [Environment]::SetEnvironmentVariable($name, ($suiteEnv[$name] ?? [NullString]::Value))
    }
    Remove-Item -LiteralPath $suiteDir -Recurse -Force -ErrorAction SilentlyContinue
}
