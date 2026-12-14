#requires -Version 7.3
# Run with: pwsh.exe -NoProfile -NonInteractive -File tests/test_win_proxifyre.ps1
$ErrorActionPreference = 'Stop'
$scripts = Join-Path (Split-Path -Parent $PSScriptRoot) 'WIKI\WIN_PROXIFYRE\scripts'
# Load the commands without installing a prompt in an existing regional session.
$inheritedActive = $env:XQ_WINTUN_ACTIVE
try {
    $env:XQ_WINTUN_ACTIVE = $null
    . (Join-Path $scripts 'xq_wintun.ps1')
} finally {
    $env:XQ_WINTUN_ACTIVE = $inheritedActive
}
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
    Test-XqConfigCase 'two rules' $false { $config.proxies += $rule }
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

    $oldPath = $env:Path
    $savedEnv = @{}
    foreach ($name in 'XQ_WINTUN_ACTIVE','XQ_WINTUN_REGION','TZ','LANG','LC_ALL','LC_CTYPE','HTTP_PROXY','HTTPS_PROXY','ALL_PROXY','NO_PROXY') {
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
class Args {
    static int Main(string[] args) {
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
        # The tray menu needs the control script; the installer must deploy it next to the two exe files.
        $installer = Get-Content -LiteralPath (Join-Path $scripts 'install.ps1') -Raw
        if ($installer -notmatch 'Copy-Item -LiteralPath \$sourceScript -Destination \$controlScript') {
            throw 'install.ps1 no longer deploys xq_wintun.ps1'
        }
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
            $wintunScript = Join-Path $scripts 'xq_wintun.ps1'
            $testLauncher = 'Invoke-XqTestShell'
            function Invoke-XqTestShell {
                if ($args[0] -ne '--') { throw 'Missing launcher separator' }
                $shell = $args[1]
                $options = $args[2..($args.Count - 1)]
                if (($options -join ' ') -match "`r|`n") { throw 'Multiline script leaked into command line' }
                $probe = @(
                    '"RESULT|" + (@($env:XQ_WINTUN_ACTIVE,$env:XQ_WINTUN_REGION,$env:TZ,$env:HTTP_PROXY,$env:LANG,$env:LC_ALL,$env:LC_CTYPE,(Get-Culture).Name,(Get-UICulture).Name) -join "|")',
                    "function global:Get-Service { [pscustomobject]@{Status='Running'} }; function global:prompt { 'P>' }; . '$wintunScript'; 'PROMPT|' + (prompt)",
                    "& '$shell' -NoLogo -NoProfile -Command "". '$wintunScript'; 'CHILD|' + (Get-Culture).Name + '|' + (Get-UICulture).Name""",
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
                Write-Output 'PASS regional shells, child pwsh inheritance, prompt tags and -NoEnv'

                $conflict = xq_wintun shell -US -SG 6>&1 | Out-String
                if ($conflict -notmatch '\[X\]' -or $conflict -match 'RESULT') { throw 'Conflicting regions accepted' }
                $env:XQ_WINTUN_ACTIVE = '1'
                $nested = xq_wintun shell -US 6>&1 | Out-String
                if ($nested -notmatch 'exit' -or $nested -match 'RESULT') { throw 'Unexpected nested shell' }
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
                if ($mode -eq 'start' -and $log -match 'RootPID=([0-9]+)') {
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
