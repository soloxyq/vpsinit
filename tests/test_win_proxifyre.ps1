# Run with powershell.exe for both validators and with pwsh.exe for the PS 7 parser.
$ErrorActionPreference = 'Stop'
$scripts = Join-Path (Split-Path -Parent $PSScriptRoot) 'WIKI\WIN_PROXIFYRE\scripts'
. (Join-Path $scripts 'xq_wintun.ps1')
$launcher = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'xq-wintun\xq-tun-run.exe'

# The tray uses System.Web.Extensions, available in Windows PowerShell 5.1.
$helper = $null
if ($PSVersionTable.PSEdition -eq 'Desktop') {
    $compiler = [Microsoft.CSharp.CSharpCodeProvider]::new()
    try {
        $options = [System.CodeDom.Compiler.CompilerParameters]::new()
        $options.GenerateInMemory = $true
        $options.ReferencedAssemblies.AddRange([string[]]@(
            'System.dll', 'System.Core.dll', 'System.Drawing.dll', 'System.Windows.Forms.dll',
            'System.ServiceProcess.dll', 'System.Web.Extensions.dll'
        ))
        $source = [IO.File]::ReadAllText((Join-Path $scripts 'xq-tun-tray.cs'))
        $result = $compiler.CompileAssemblyFromSource($options, $source)
        if ($result.Errors.HasErrors) { throw ($result.Errors -join [Environment]::NewLine) }
        $helper = $result.CompiledAssembly.GetType('XqWinTunTray.ConfigHelper', $true)
    } finally {
        $compiler.Dispose()
    }
}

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
    # Provide both paths in memory, even if ProxiFyre has never been installed.
    $ps = & {
        function Test-Path { param($LiteralPath) $LiteralPath -in @('config.json', $launcher) }
        function Get-Content { $json }
        Test-XqProxiFyreConfig -ConfigPath 'config.json' -LauncherPath $launcher
    }
    if ($ps.Valid -ne $Expected) { throw "PowerShell $Label expected $Expected, got $($ps.Valid) $($ps.Reason)" }

    if ($helper) {
        $check = [object[]]@([string]::Copy($json), $null, $null)
        if ($helper.GetMethod('ValidateAppConfigJson').Invoke($null, $check) -ne $Expected) {
            throw "Tray $Label expected $Expected, got $($check[2])"
        }
        if ($Label -like '*exclud*') {
            $read = [object[]]@([string]::Copy($json), $null, $null, $null)
            if ($helper.GetMethod('TryReadEntryLists').Invoke($null, $read) -ne $Expected) {
                throw "List and save validation differ for $Label"
            }
        }
        $add = $helper.GetMethod('TryAddAppToFirstRule')
        $edit = [object[]]@([string]::Copy($json), [string]::Copy($launcher), $null, $null)
        if ($add.Invoke($null, $edit) -ne ($Expected -or $Repair)) {
            throw "Add launcher failed expectation for $Label. $($edit[3])"
        }
        if ($Repair) {
            $repaired = ConvertFrom-Json -InputObject $edit[2]
            $apps = $repaired.proxies[0].appNames
            if ($apps -notcontains $launcher -or $apps.Count -ne ($rule.appNames.Count + 1)) {
                throw "Incorrect repaired appNames for $Label"
            }
            foreach ($app in $rule.appNames) {
                if ($apps -cnotcontains $app) { throw "Lost existing app $app" }
            }
            $duplicate = [object[]]@($edit[2], $launcher.ToUpperInvariant(), $null, $null)
            if (-not $add.Invoke($null, $duplicate) -or $duplicate[2] -cne $edit[2]) { throw 'Duplicate launcher' }
            $other = [object[]]@([string]::Copy($json), 'another.exe', $null, $null)
            if ($add.Invoke($null, $other)) { throw "Accepted missing launcher for $Label" }
        }
    }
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

if ($helper) {
    $form = $helper.Assembly.GetType('XqWinTunTray.ConfigForm', $true)
    foreach ($port in '99999', 'abc', '', '0', ' 80', '1', '3066', '65535') {
        $inputArgs = [object[]]@('127.0.0.1', [string]::Copy($port), $null, 0)
        $valid = $form.GetMethod('TryReadEndpointInput').Invoke($null, $inputArgs)
        if ($valid -ne ($port -in '1','3066','65535')) { throw "Port validation failed for '$port'" }
    }
    foreach ($address in '', 'bad host', 'http://localhost', 'example/path') {
        $inputArgs = [object[]]@([string]::Copy($address), '3066', $null, 0)
        if ($form.GetMethod('TryReadEndpointInput').Invoke($null, $inputArgs)) { throw "Invalid host $address accepted" }
    }
    $dirty = $form.GetMethod('HasUnsavedChanges')
    if (!$dirty.Invoke($null, @('a','a',$true)) -or !$dirty.Invoke($null, @('b','a',$false)) -or
        $dirty.Invoke($null, @('a','a',$false))) { throw 'Pending edits lost or flagged incorrectly' }
    Write-Output 'PASS endpoint validation and pending edits'

    function Invoke-XqTestEdit([string]$Method, [string]$Json, [string]$Entry) {
        $edit = [object[]]@([string]::Copy($Json), [string]::Copy($Entry), $null, $null)
        if (!$helper.GetMethod($Method).Invoke($null, $edit)) { throw "$Method failed. $($edit[3])" }
        return $edit[2]
    }
    $rule = @{enabled=$true; includeChildren=$true; appNames=@($launcher,'WeChat.exe','wechat.exe')
        socks5ProxyEndpoint='127.0.0.1:3066'; supportedAddressFamilies=@('IPv4')}
    $json = ConvertTo-Json -Depth 6 -Compress -InputObject @{
        bypassLan=$true; proxies=@($rule); excludes=@('ONE.exe','one.exe','keep.exe')
    }
    $json = Invoke-XqTestEdit TryRemoveAppFromFirstRule $json 'WECHAT.EXE'
    $json = Invoke-XqTestEdit TryRemoveExclude $json 'one.exe'
    $json = Invoke-XqTestEdit TryAddExclude $json 'C:\[Dev]\Other App.exe'
    if ((Invoke-XqTestEdit TryAddExclude $json 'c:\[dev]\OTHER APP.exe') -cne $json) { throw 'Duplicate exclude' }
    $read = [object[]]@([string]::Copy($json), $null, $null, $null)
    if (!$helper.GetMethod('TryReadEntryLists').Invoke($null, $read) -or $read[1].Count -ne 1 -or
        $read[1][0] -ne $launcher -or ($read[2] -join '|') -cne 'keep.exe|C:\[Dev]\Other App.exe') {
        throw 'Unexpected entries after list edits'
    }
    $locked = [object[]]@([string]::Copy($json), $launcher.ToUpperInvariant(), $null, $null)
    if ($helper.GetMethod('TryRemoveAppFromFirstRule').Invoke($null,$locked)) { throw 'Launcher removed' }
    Write-Output 'PASS list edits, duplicate removal and launcher protection'

    $folder = $helper.GetMethod('IsBroadFolder')
    $shell = $helper.GetMethod('FindShellHostMatch')
    if (!$folder.Invoke($null, @("$env:WINDIR\System32\**")) -or !$folder.Invoke($null, @('C:\**')) -or
        $folder.Invoke($null, @('C:\Apps\Example\**'))) { throw 'Unexpected broad folder classification' }
    if ($shell.Invoke($null, @('cmd*.exe',$false)) -ne 'cmd.exe' -or
        $shell.Invoke($null, @('PWS?.exe',$true)) -ne 'pwsh.exe' -or
        $shell.Invoke($null, @('editor.exe',$false))) { throw 'Unexpected shell warning' }
    Write-Output 'PASS broad folders and shell patterns'
}

# Exercise the real launcher and a local shim without the service or any network calls.
& {
    function Get-Service { [pscustomobject]@{Status='Running'} }
    function Test-XqProxiFyreConfig { [pscustomobject]@{Valid=$true; Host='127.0.0.1'; Port=3066} }
    function Test-XqSocks5Upstream { [pscustomobject]@{Socks5Tcp=$true; UdpAssociate=$true} }
    function Start-XqTrayIfAvailable {}
    $oldPath = $env:Path
    $temp = Join-Path ([IO.Path]::GetTempPath()) ('xq test ' + [guid]::NewGuid().ToString('N'))
    $bin = Join-Path $temp 'xq-wintun'
    $shim = Join-Path $bin 'xq-argv.cmd'
    $other = Join-Path $bin 'xq args & batch.bat'
    $exe = Join-Path $bin 'xq-tun-run.exe'
    $source = Join-Path $bin 'args.cs'
    $echoExe = Join-Path $bin 'args.exe'
    $resultPath = Join-Path $bin 'args.txt'
    $compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
    $null = [IO.Directory]::CreateDirectory($bin)
    try {
        $env:Path = "$bin;$oldPath"
        $echoCode = @'
using System.IO;
class Args {
    static int Main(string[] args) {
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
        & $compiler /nologo /warn:4 /target:exe /out:$echoExe $source
        if ($LASTEXITCODE) { throw 'Argument helper compilation failed' }

        # Redirect just the launcher without changing the Windows profile or cache path.
        function Join-Path {
            param($Path, $ChildPath)
            if ($ChildPath -eq 'xq-wintun\xq-tun-run.exe') { return $exe }
            Microsoft.PowerShell.Management\Join-Path -Path $Path -ChildPath $ChildPath
        }
        $values = @('a=1&b=2','hello world','x|y','a<b>c','^foo','a=b,c;d','(a)','%PATH%','!test!',
                    'https://example.invalid/?a=hello%20world&b=%2F','C:\a b\','','end')
        foreach ($target in 'xq-argv', $other, $echoExe) {
            foreach ($mode in 'run','start') {
                $expected = $values
                $command = @($mode,$target) + $expected
                $log = xq_wintun @command 6>&1 | Out-String
                if ($mode -eq 'run' -and $LASTEXITCODE -ne 17) { throw "Exit code $LASTEXITCODE for $target. $log" }
                if ($mode -eq 'start' -and $log -match 'RootPID=([0-9]+)') {
                    $process = Get-Process -Id ([int]$Matches[1]) -ErrorAction SilentlyContinue
                    if ($process -and !$process.WaitForExit(10000)) {throw 'Timed out waiting for test launcher'}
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
        foreach ($file in $source,$exe,$echoExe,$shim,$other,$resultPath) { [IO.File]::Delete($file) }
        [IO.Directory]::Delete($bin,$false)
        [IO.Directory]::Delete($temp,$false)
    }
}
