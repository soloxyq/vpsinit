#requires -Version 7.3
# Run the two real install scripts with private install paths and simulated MSI, service and tray operations.
$ErrorActionPreference = 'Stop'
$scripts = Join-Path $PSScriptRoot '..\WIKI\WIN_PROXIFYRE\scripts'
$root = Join-Path ([IO.Path]::GetTempPath()) ("xq install ' " + [guid]::NewGuid().ToString('N'))
$cache = Join-Path $root 'packages'
$installer = Join-Path $root 'install.ps1'
$control = Join-Path $root 'xq_wintun.ps1'
$old = @{}
foreach ($key in 'ProgramFiles','LOCALAPPDATA','XQ_WINTUN_ACTIVE') {
    $old[$key] = [Environment]::GetEnvironmentVariable($key)
}
$events = [Collections.Generic.List[string]]::new()
$sim = @{Service='Stopped'; Host='127.0.0.1'; Port=3066; MsiExit=0}
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

function Get-Service($Name) {
    if ($Name -eq 'ProxiFyreService') { [pscustomobject]@{Status=$sim.Service} }
}
function Start-Service($Name) {
    if ($Name -ne 'ProxiFyreService') { throw "Unexpected service $Name" }
    $events.Add('Start')
    if ($sim.FailStart) { throw 'Simulated start failure' }
    $sim.Service = 'Running'
}
function Restart-Service($Name, [switch]$Force) {
    if ($Name -ne 'ProxiFyreService') { throw "Unexpected service $Name" }
    $events.Add('Restart')
    if ($sim.FailRestart) { throw 'Simulated restart failure' }
}
function Stop-Service { throw 'Unexpected Stop-Service' }
function Stop-Process($InputObject, [switch]$Force) {
    if ($InputObject -ne $fakeTray) { throw 'Unexpected Stop-Process' }
    if ($sim.SaveDuringInstall) { [IO.File]::AppendAllText($config, ' ') }
    $events.Add('StopTray')
}
function Start-Process($FilePath, $ArgumentList, $Verb, $WindowStyle, [switch]$Wait, [switch]$PassThru) {
    # Every caller reads the exit code, which the real cmdlet returns only with -PassThru.
    if (-not $PassThru) { throw "Start-Process without -PassThru: $FilePath" }
    if ($FilePath -eq "$PSHOME\pwsh.exe" -and $Verb -eq 'RunAs') {
        $file = $ArgumentList.IndexOf('-File') + 1
        if ($ArgumentList[$file].Trim('"') -ne (Join-Path $root 'install-admin.ps1')) { throw 'Unexpected UAC helper' }
        $options = @{}
        for ($i = $file + 1; $i -lt $ArgumentList.Count; $i += 2) {
            $options[$ArgumentList[$i].TrimStart('-')] = $ArgumentList[$i + 1].Trim('"')
        }
        if ($sim.CrashAdmin) { return [pscustomobject]@{ExitCode=23} }
        try {
            & (Join-Path $root 'install-admin.ps1') @options
            return [pscustomobject]@{ExitCode=0}
        } catch {
            return [pscustomobject]@{ExitCode=1}
        }
    }
    if ($FilePath -ne 'msiexec.exe') { throw "Unexpected process $FilePath" }
    # The elevated helper starts in System32 and must install from its own admin-only staging copy under ProgramFiles.
    if ($ArgumentList -notmatch '^/i "([^"]+)"' -or -not [IO.Path]::IsPathFullyQualified($Matches[1])) {
        throw "Relative MSI path: $ArgumentList"
    }
    if (-not $Matches[1].StartsWith($env:ProgramFiles, [StringComparison]::OrdinalIgnoreCase)) {
        throw "MSI was not copied to admin staging under ProgramFiles: $($Matches[1])"
    }
    if ($ArgumentList -match 'ProxiFyre-') {
        $events.Add('MSI')
        if ($sim.MsiDeletes) { [IO.File]::Delete($config) } else { [IO.File]::WriteAllText($config, 'MSI defaults') }
        if ($sim.MsiLocksConfig) { [IO.File]::SetAttributes($config, 'ReadOnly') }
        if ($sim.MsiStops) { $sim.Service = 'Stopped' }
        return [pscustomobject]@{ExitCode=$sim.MsiExit} | Add-Member -MemberType ScriptMethod -Name WaitForExit -Value { } -PassThru
    }
    [pscustomobject]@{ExitCode=0}
}
function Invoke-WebRequest($Uri, $OutFile, $Proxy) {
    if ($Proxy -ne "socks5://$($sim.Host):$($sim.Port)") { throw "Wrong download proxy $Proxy" }
    [IO.File]::WriteAllBytes($OutFile, [byte[]]::new($pkg.Bytes))
}
$msiHashes = @{
    'Windows.Packet.Filter.3.6.2.1.x64.msi' = '9c388c0b7f189f7fa98720bae2caecf7d64f30910838b80b438ecf8956b8502c'
    'ProxiFyre-2.10.0-win-x64.msi'          = '8e161a37c492cdaf6ccdacc41f7fe1f818a3e3037f65c39d1842a792cd6e7a31'
}
function Get-FileHash($LiteralPath, $Algorithm) {
    if ($LiteralPath -match '\.msi(\.part)?$') {
        if ($sim.TamperMsiHash) { return @{Hash=('0' * 64)} }
        $leaf = [IO.Path]::GetFileName($LiteralPath) -replace '\.part$', ''
        if ($msiHashes.ContainsKey($leaf)) { return @{Hash=$msiHashes[$leaf]} }
        if ($pkg) { return @{Hash=$pkg.Sha256} }
    }
    Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath $LiteralPath
}
function Get-AuthenticodeSignature([string]$FilePath, [string]$LiteralPath) {
    # Like the real cmdlet, -FilePath takes wildcards: a path they do not match gives no result and no error.
    $path = if ($LiteralPath) { $LiteralPath } else { @(Resolve-Path -Path $FilePath -ErrorAction SilentlyContinue)[0].ProviderPath }
    if ($path -and [IO.File]::Exists($path)) {
        if ($sim.InvalidMsiSig) { return @{Status='NotSigned'} }
        @{Status='Valid'}
    }
}
function Get-ItemProperty { @{Release=533509} }
function Get-Item($LiteralPath) {
    if ($LiteralPath -eq (Join-Path $pfDir 'ProxiFyre.exe')) { return @{VersionInfo=@{FileVersion='2.10.0'}} }
    if ($LiteralPath -like '*.dll') { return @{VersionInfo=@{FileVersion='14.44.35211.0'}} }
    Microsoft.PowerShell.Management\Get-Item -LiteralPath $LiteralPath
}

function Test-XqInstall($label, $params, $expected, $errorPattern) {
    $events.Clear()
    $failure = $null
    $splat = @{CacheDir=$cache}
    foreach ($key in $params.Keys) { $splat[$key] = $params[$key] }
    try { & $installer @splat 6>$null }
    catch { $failure = $_.Exception.Message }
    if (($events -join ',') -ne $expected -or ($errorPattern -and $failure -notmatch $errorPattern) -or
        ($failure -and -not $errorPattern)) {
        throw "$label events=$($events -join ',') error=$failure"
    }
}
# Run the elevated helper directly, as the UAC branch does, and check what it reports through its error file.
function Invoke-XqAdmin($label, $params, $expected, $errorPattern) {
    $events.Clear()
    $failure = $null
    $errorFile = Join-Path $root 'admin.err'
    [IO.File]::Delete($errorFile)
    $splat = @{
        WinpkPath = Join-Path $cache 'Windows.Packet.Filter.3.6.2.1.x64.msi'
        PfPath = Join-Path $cache 'ProxiFyre-2.10.0-win-x64.msi'
        LauncherPath = $exe
        Endpoint = "$($sim.Host):$($sim.Port)"
        OriginalHash = (Get-FileHash -LiteralPath $config).Hash
        ErrorFile = $errorFile
    }
    foreach ($key in $params.Keys) { $splat[$key] = $params[$key] }
    try { & (Join-Path $root 'install-admin.ps1') @splat }
    catch { $failure = $_.Exception.Message }
    $reported = if ([IO.File]::Exists($errorFile)) { [IO.File]::ReadAllText($errorFile) }
    if (($events -join ',') -ne $expected -or ($errorPattern -and $failure -notmatch $errorPattern) -or
        ($failure -and -not $errorPattern) -or $reported -ne $failure) {
        throw "$label events=$($events -join ',') error=$failure reported=$reported"
    }
}
# The install lock that install-admin.ps1 holds while it runs, and install.ps1 looks for first.
$lockName = 'Global\XqWinTunInstall_v1'
function Test-XqLockOpen {
    $lock = $null
    try { $open = [Threading.Mutex]::TryOpenExisting($lockName, [ref]$lock) }
    catch [UnauthorizedAccessException] { return $true }
    if ($lock) { $lock.Dispose() }
    $open
}
# Another process takes the lock, as a hidden elevated helper does while it runs on after Ctrl+C in a normal window.
# -Restricted gives it a lock that this user cannot open, as one made by an elevated process may be.
function Start-XqLockHolder([switch]$Restricted) {
    $id = [guid]::NewGuid().ToString('N')
    $holder = @{Ready = Join-Path $root "lock-$id.ready"; Quit = Join-Path $root "lock-$id.quit"}
    $start = [Diagnostics.ProcessStartInfo]::new("$PSHOME\pwsh.exe")
    foreach ($arg in '-NoProfile', '-NonInteractive', '-File', $holderScript, '-Name', $lockName, '-Ready', $holder.Ready, '-Quit', $holder.Quit) {
        $start.ArgumentList.Add($arg)
    }
    if ($Restricted) { $start.ArgumentList.Add('-Restricted') }
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $holder.Process = [Diagnostics.Process]::Start($start)
    $clock = [Diagnostics.Stopwatch]::StartNew()
    while (-not [IO.File]::Exists($holder.Ready) -and -not $holder.Process.HasExited -and $clock.ElapsedMilliseconds -lt 20000) {
        Start-Sleep -Milliseconds 20
    }
    if (-not [IO.File]::Exists($holder.Ready)) {
        $holder.Process.Kill()
        $null = $holder.Process.WaitForExit(5000)
        throw 'Install lock holder did not start'
    }
    $holder
}
function Stop-XqLockHolder($holder) {
    [IO.File]::WriteAllText($holder.Quit, '')
    if (-not $holder.Process.WaitForExit(20000)) {
        $holder.Process.Kill()
        $null = $holder.Process.WaitForExit(5000)
        throw 'Install lock holder did not exit'
    }
}
# A helper ended without releasing the lock while another process had it open, so the lock is abandoned. Run $install
# then: it must take the lock over, carry on with the stopped service, and release the lock when it ends.
function Test-XqAbandonedLock([scriptblock]$install) {
    $holder = Start-XqLockHolder
    $keep = $null
    try {
        if (-not [Threading.Mutex]::TryOpenExisting($lockName, [ref]$keep)) { throw 'Install lock not found' }
        Stop-XqLockHolder $holder
        $sim.Service = 'Stopped'
        & $install
        # The install ran on this thread, so only another thread can tell whether it let the lock go.
        $check = [powershell]::Create().AddScript({
            param($Name)
            $lock = [Threading.Mutex]::OpenExisting($Name)
            try {
                $taken = $lock.WaitOne(0)
                if ($taken) { $lock.ReleaseMutex() }
                $taken
            } finally { $lock.Dispose() }
        }).AddArgument($lockName)
        try { $released = $check.Invoke() } finally { $check.Dispose() }
        if (-not $released[0]) { throw 'Install lock still held after the install ended' }
    } finally {
        # Kill() does nothing to a process that has already ended.
        $holder.Process.Kill()
        $null = $holder.Process.WaitForExit(5000)
        if ($keep) { $keep.Dispose() }
    }
}
# Every run of this test takes the machine-wide install lock, so runs must not overlap: a second run waits here for
# the first to end. It polls, so that Ctrl+C works while it waits. An elevated run's lock may not open from here, and
# is waited for the same way.
$testLock = $null
$ownsTestLock = $false
$clock = [Diagnostics.Stopwatch]::StartNew()
try {
    while (-not $ownsTestLock) {
        try {
            $testLock ??= [Threading.Mutex]::new($false, 'Global\XqWinTunInstallTest_v1')
            $ownsTestLock = $testLock.WaitOne(0)
        } catch [Threading.AbandonedMutexException] { $ownsTestLock = $true } catch [UnauthorizedAccessException] { }
        if (-not $ownsTestLock) {
            if ($clock.Elapsed.TotalMinutes -ge 5) { throw 'Another run of this test has not ended after 5 minutes' }
            Start-Sleep -Milliseconds 200
        }
    }
    $null = [IO.Directory]::CreateDirectory($root)
    # A real install that is running holds the install lock too, and would make the cases below fail.
    if (Test-XqLockOpen) { throw "$lockName is held: an install is running. Run the tests after it ends." }
    $env:ProgramFiles = Join-Path $root 'Program Files'
    $env:LOCALAPPDATA = Join-Path $root 'Local'
    $env:XQ_WINTUN_ACTIVE = $null
    $pfDir = Join-Path $env:ProgramFiles 'ProxiFyre'
    $null = [IO.Directory]::CreateDirectory($pfDir)
    $config = Join-Path $pfDir 'app-config.json'
    $deployed = Join-Path $env:LOCALAPPDATA 'xq-wintun\xq_wintun.ps1'
    $exe = Join-Path $env:LOCALAPPDATA 'xq-wintun\xq-tun-run.exe'
    foreach ($file in 'install.ps1','install-admin.ps1','xq_wintun.ps1','xq-tun-run.cs','xq-tun-tray.cs') {
        Copy-Item -LiteralPath (Join-Path $scripts $file) -Destination $root
    }
    # The installer dot-sources the control script. Replace only the external operations in its private copy.
    $fakeTray = [pscustomobject]@{Id=1}
    $fakeTray | Add-Member -MemberType ScriptMethod -Name WaitForExit -Value { $true }
    Add-Content -LiteralPath $control -Value @'
function Test-XqSocks5Upstream($ProxyHost,$ProxyPort) {
    if ($ProxyHost -ne $sim.Host -or $ProxyPort -ne $sim.Port) { throw "Wrong probe $ProxyHost $ProxyPort" }
    $events.Add('Probe')
    @{Socks5Tcp=$true; UdpAssociate=$true}
}
function Get-XqSessionProcess { if ($sim.Tray) { $fakeTray } }
function Start-XqTrayIfAvailable { $events.Add('Tray') }
function xq_wintun { $events.Add('Status') }
'@
    Test-XqInstall 'empty cache' @{Check=$true; CacheDir=''} '' 'CacheDir'
    Test-XqInstall 'whitespace cache' @{Check=$true; CacheDir='   '} '' 'CacheDir'
    Test-XqInstall 'registry cache' @{Check=$true; CacheDir='HKCU:\Software\xq'} '' 'CacheDir'
    Test-XqInstall 'preflight' @{Check=$true} 'Probe'
    if ((Test-Path -LiteralPath $cache) -or (Test-Path -LiteralPath $deployed)) { throw '-Check changed disk' }
    Test-XqInstall 'first' @{} 'Probe,MSI,Tray,Status'
    if ((Test-Path -LiteralPath "$config.bak") -or (Get-Content -Raw $config | ConvertFrom-Json).proxies[0].socks5ProxyEndpoint -ne '127.0.0.1:3066') {
        throw 'First install kept MSI defaults or backed them up as user data'
    }
    if ((Get-FileHash $deployed).Hash -ne (Get-FileHash $control).Hash) { throw 'Control script not deployed' }
    Write-Output 'PASS read-only preflight, first install over MSI defaults and control script deployment'

    $custom = [IO.File]::ReadAllText($config).Replace('127.0.0.1:3066', 'proxy.test:16789').Replace('Info', 'Debug')
    [IO.File]::WriteAllText($config, $custom)
    [IO.File]::WriteAllText("$config.bak", 'prior backup')
    [IO.File]::WriteAllText($deployed, 'old script')
    $sim.Host = 'proxy.test'
    $sim.Port = 16789
    $sim.Tray = $true
    $sim.Service = 'Running'
    # A running launcher locks the exe that is about to be recompiled. One started from an elevated window locks it
    # too, while its process path stays unreadable from here.
    $lock = [IO.File]::Open($exe, 'Open', 'Read', 'Read')
    try { Test-XqInstall 'launcher in use' @{Check=$true} '' '\[TUN\]' } finally { $lock.Dispose() }
    # A running route slot launcher must also block preflight, and a free slot launcher must be synced after recompile.
    $slotDir = Join-Path (Split-Path -Parent $exe) 'routes'
    $null = [IO.Directory]::CreateDirectory($slotDir)
    $slotExe = Join-Path $slotDir 'xq-tun-run-17001.exe'
    [IO.File]::WriteAllText($slotExe, 'outdated-slot')
    $slotLock = [IO.File]::Open($slotExe, 'Open', 'Read', 'Read')
    try { Test-XqInstall 'slot launcher in use' @{Check=$true} '' '\[TUN\]' } finally { $slotLock.Dispose() }
    [IO.File]::Delete($exe)
    # Download again: the packages must also come through the preserved upstream.
    Get-ChildItem -LiteralPath $cache -Filter '*.msi' | Remove-Item
    Test-XqInstall 'reinstall' @{} 'Probe,StopTray,MSI,Restart,Tray,Status'
    if ((Get-FileHash -LiteralPath $slotExe).Hash -ne (Get-FileHash -LiteralPath $exe).Hash) {
        throw 'Reinstall did not refresh route slot launcher copy'
    }
    if ([IO.File]::ReadAllText($config) -cne $custom -or [IO.File]::ReadAllText("$config.bak") -ne 'prior backup' -or
        [IO.File]::ReadAllText("$deployed.bak") -ne 'old script' -or (Get-FileHash $deployed).Hash -ne (Get-FileHash $control).Hash) {
        throw 'Reinstall lost settings, backup or control script'
    }
    Test-XqInstall 'port conflict' @{ProxyPort=16789} '' '-ResetConfig'
    Test-XqInstall 'host conflict' @{ProxyHost='localhost'} '' '-ResetConfig'
    $sim.MsiExit = 1603
    Test-XqInstall 'failed MSI' @{} 'Probe,StopTray,MSI,Tray' '1603'
    if ([IO.File]::ReadAllText($config) -cne $custom) { throw 'MSI failure lost settings' }
    # If a failing MSI stopped the previously running service, the helper restarts it before reporting the MSI error.
    $sim.MsiStops = $true
    Test-XqInstall 'failed MSI stopped service' @{} 'Probe,StopTray,MSI,Start,Tray' '1603'
    if ($sim.Service -ne 'Running') { throw 'Service stopped by failed MSI was not restarted' }
    $sim.FailStart = $true
    Test-XqInstall 'failed MSI and service restart' @{} 'Probe,StopTray,MSI,Start,Tray' '1603.*恢复启动'
    $sim.FailStart = $false
    $sim.MsiStops = $false
    $sim.Service = 'Running'
    # A relative cache folder: neither .NET nor the elevated helper uses the PowerShell location.
    Push-Location -LiteralPath $root
    try { Test-XqInstall 'relative cache' @{CacheDir='packages'} 'Probe,StopTray,MSI,Tray' '1603' } finally { Pop-Location }
    # When writing the settings back fails too, both causes must be reported.
    $sim.MsiLocksConfig = $true
    Test-XqInstall 'failed MSI and restore' @{} 'Probe,StopTray,MSI,Tray' '恢复.*1603'
    $sim.MsiLocksConfig = $false
    [IO.File]::SetAttributes($config, 'Normal')
    [IO.File]::WriteAllText($config, $custom)
    $sim.MsiExit = 0
    $sim.MsiDeletes = $true
    $sim.MsiStops = $true
    Test-XqInstall 'MSI removed config and stopped service' @{} 'Probe,StopTray,MSI,Start,Tray,Status'
    if ([IO.File]::ReadAllText($config) -cne $custom) { throw 'Config removed by MSI was not restored' }
    $sim.MsiDeletes = $false
    $sim.MsiStops = $false

    # Ctrl+C while the MSI runs: msiexec keeps running, and a stop that interrupts a command skips catch blocks and runs
    # only finally blocks. Run the helper in its own runspace, with stand-ins for every system command it reaches. A
    # hidden pwsh plays msiexec: it overwrites the settings only after the test has pressed Ctrl+C.
    $go = Join-Path $root 'msi-go'
    $standIn = Join-Path $root 'msi-stand-in.ps1'
    [IO.File]::WriteAllText($standIn, @'
param($Go, $Config)
for ($i = 0; $i -lt 1500 -and -not [IO.File]::Exists($Go); $i++) { Start-Sleep -Milliseconds 20 }
[IO.File]::WriteAllText($Config, 'MSI defaults')
'@)
    $state = [hashtable]::Synchronized(@{})
    $helper = [powershell]::Create().AddScript({
        param($Admin, $Config, $State, $Hash, $Launcher, $StandIn, $Go, $WinpkMsiPath, $PfMsiPath)
        function Get-Service { }
        function Start-Service { throw 'Unexpected Start-Service' }
        function Restart-Service { throw 'Unexpected Restart-Service' }
        function Stop-Service { throw 'Unexpected Stop-Service' }
        function Get-FileHash($LiteralPath, $Algorithm) {
            $leaf = [IO.Path]::GetFileName($LiteralPath)
            if ($leaf -eq 'Windows.Packet.Filter.3.6.2.1.x64.msi') { return @{Hash='9c388c0b7f189f7fa98720bae2caecf7d64f30910838b80b438ecf8956b8502c'} }
            if ($leaf -eq 'ProxiFyre-2.10.0-win-x64.msi') { return @{Hash='8e161a37c492cdaf6ccdacc41f7fe1f818a3e3037f65c39d1842a792cd6e7a31'} }
            Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath $LiteralPath
        }
        function Get-AuthenticodeSignature([string]$LiteralPath) { @{Status='Valid'} }
        function Start-Process($FilePath, $ArgumentList, [switch]$Wait, [switch]$PassThru) {
            if (-not $PassThru) { throw "Start-Process without -PassThru: $FilePath" }
            if ($ArgumentList -notmatch 'ProxiFyre-') { return [pscustomobject]@{ExitCode=0} }
            $msi = Microsoft.PowerShell.Management\Start-Process -FilePath "$PSHOME\pwsh.exe" -WindowStyle Hidden -PassThru `
                -ArgumentList "-NoProfile -NonInteractive -File `"$StandIn`" -Go `"$Go`" -Config `"$Config`""
            $State.Msi = $msi
            # Like the real cmdlet, -Wait gives way to Ctrl+C at once and leaves the process running.
            if ($Wait) { while (-not $msi.HasExited) { Start-Sleep -Milliseconds 20 } }
            $msi
        }
        & $Admin -WinpkPath $WinpkMsiPath -PfPath $PfMsiPath `
            -LauncherPath $Launcher -Endpoint 'proxy.test:16789' -OriginalHash $Hash
    }).AddParameters(@{
        Admin = (Join-Path $root 'install-admin.ps1'); Config = $config; State = $state
        Hash = (Get-FileHash -LiteralPath $config).Hash; Launcher = $exe; StandIn = $standIn; Go = $go
        WinpkMsiPath = (Join-Path $cache 'Windows.Packet.Filter.3.6.2.1.x64.msi')
        PfMsiPath = (Join-Path $cache 'ProxiFyre-2.10.0-win-x64.msi')
    })
    try {
        $run = $helper.BeginInvoke()
        $clock = [Diagnostics.Stopwatch]::StartNew()
        while (-not $state.Msi -and -not $run.IsCompleted -and $clock.ElapsedMilliseconds -lt 20000) {
            Start-Sleep -Milliseconds 20
        }
        if (-not $state.Msi) { throw "Interrupted MSI case did not start: $($helper.InvocationStateInfo.Reason)" }
        # Let the helper reach its wait for the MSI and press Ctrl+C. Only then may the MSI overwrite the settings.
        Start-Sleep -Milliseconds 1000
        $stop = $helper.BeginStop($null, $null)
        Start-Sleep -Milliseconds 500
        [IO.File]::WriteAllText($go, '')
        if (-not $stop.AsyncWaitHandle.WaitOne(20000) -or -not $state.Msi.WaitForExit(20000)) {
            throw 'Interrupted MSI case did not finish'
        }
        $helper.EndStop($stop)
        if ($helper.InvocationStateInfo.State -ne 'Stopped') {
            throw "Ctrl+C case ended as $($helper.InvocationStateInfo.State): $($helper.InvocationStateInfo.Reason)"
        }
    } finally {
        if ($state.Msi -and -not $state.Msi.HasExited) { try { $state.Msi.Kill() } catch { } }
        $helper.Dispose()
    }
    if ([IO.File]::ReadAllText($config) -cne $custom) { throw 'Ctrl+C during the MSI lost settings' }
    Write-Output 'PASS preserve custom endpoint and download proxy, launcher in use, missing launcher, script backup, option conflicts, relative cache and MSI recovery after failure and Ctrl+C'

    # Elevated MSI re-verification: tampering with cached MSI hash, length or Authenticode signature before elevation must block msiexec.
    $sim.TamperMsiHash = $true
    Invoke-XqAdmin 'elevated tampered MSI hash' @{} '' '提权复验失败'
    $sim.TamperMsiHash = $false
    $pfCacheMsi = Join-Path $cache 'ProxiFyre-2.10.0-win-x64.msi'
    $savedPfMsiBytes = [IO.File]::ReadAllBytes($pfCacheMsi)
    try {
        [IO.File]::WriteAllBytes($pfCacheMsi, [byte[]](1, 2, 3))
        Invoke-XqAdmin 'elevated tampered MSI length' @{} '' '提权复验失败'
    } finally {
        [IO.File]::WriteAllBytes($pfCacheMsi, $savedPfMsiBytes)
    }
    # Force WinpkFilter install branch ($needWinpk=$true because Get-Service mock returns null for NDISRD) with invalid Authenticode signature
    $sim.InvalidMsiSig = $true
    try {
        Invoke-XqAdmin 'elevated invalid WinpkFilter signature' @{} '' '数字签名无效'
    } finally {
        $sim.InvalidMsiSig = $false
    }
    if (Get-ChildItem -LiteralPath $env:ProgramFiles -Filter 'xq-wintun-msi-stage-*' -ErrorAction SilentlyContinue) {
        throw 'Admin MSI staging directory was left behind'
    }

    [IO.File]::WriteAllText((Join-Path $pfDir 'ProxiFyre.exe'), '')
    $before = [IO.File]::GetLastWriteTimeUtc($config)
    [IO.File]::WriteAllText((Join-Path $cache 'install-admin-stale.err'), 'left after Ctrl+C')
    Test-XqInstall 'check keeps stale err' @{Check=$true} 'Probe'
    if (-not (Test-Path -LiteralPath (Join-Path $cache 'install-admin-stale.err'))) { throw '-Check deleted stale err' }
    Test-XqInstall 'scripts only' @{} 'Probe,StopTray,Tray,Status'
    if (Test-Path -LiteralPath (Join-Path $cache 'install-admin-stale.err')) { throw 'Stale err file not cleaned' }
    if ([IO.File]::GetLastWriteTimeUtc($config) -ne $before -or [IO.File]::ReadAllText("$config.bak") -ne 'prior backup') {
        throw 'Updating only scripts modified config or backup'
    }

    # A cache folder whose name holds brackets: its paths must be taken literally, not as wildcards. The packages are
    # downloaded into it afresh, so the signature check runs there too.
    $bracketCache = Join-Path $root 'packages [1]'
    $null = [IO.Directory]::CreateDirectory($bracketCache)
    [IO.File]::WriteAllText((Join-Path $bracketCache 'install-admin-stale.err'), 'left after Ctrl+C')
    Test-XqInstall 'bracketed cache' @{CacheDir=$bracketCache} 'Probe,StopTray,Tray,Status'
    if (Test-Path -LiteralPath (Join-Path $bracketCache 'install-admin-stale.err')) { throw 'Stale err file not cleaned from a bracketed cache' }

    # While another install holds the lock, install.ps1 stops before its upstream probe, downloads and the tray, and
    # the helper stops before it changes anything. With the service stopped and -StartService, a helper that went on
    # would start it.
    $holderScript = Join-Path $root 'lock-holder.ps1'
    [IO.File]::WriteAllText($holderScript, @'
param($Name, $Ready, $Quit, [switch]$Restricted)
if ($Restricted) {
    # Only SYSTEM may open it.
    $rules = [Security.AccessControl.MutexSecurity]::new()
    $system = [Security.Principal.SecurityIdentifier]::new([Security.Principal.WellKnownSidType]::LocalSystemSid, $null)
    $rules.AddAccessRule([Security.AccessControl.MutexAccessRule]::new($system, 'FullControl', 'Allow'))
    $created = $false
    $lock = [Threading.MutexAcl]::Create($false, $Name, [ref]$created, $rules)
} else {
    $lock = [Threading.Mutex]::new($false, $Name)
}
$null = $lock.WaitOne()
[IO.File]::WriteAllText($Ready, '')
for ($i = 0; $i -lt 1500 -and -not [IO.File]::Exists($Quit); $i++) { Start-Sleep -Milliseconds 20 }
# Ends without releasing the lock, like a helper that is killed. If another process still has it open, it is abandoned.
'@)
    $settings = [IO.File]::ReadAllText($config)
    $sim.Service = 'Stopped'
    $holder = Start-XqLockHolder
    try {
        Test-XqInstall 'install running, preflight' @{Check=$true} '' '另一个提权安装'
        Test-XqInstall 'install running' @{StartService=$true} '' '另一个提权安装'
        Invoke-XqAdmin 'helper while install running' @{StartService=1} '' '另一个提权安装'
    } finally { Stop-XqLockHolder $holder }
    $holder = Start-XqLockHolder -Restricted
    try {
        Test-XqInstall 'elevated install running' @{StartService=$true} '' '另一个提权安装'
        Invoke-XqAdmin 'helper while elevated install running' @{StartService=1} '' '另一个提权安装'
    } finally { Stop-XqLockHolder $holder }
    # The holder has ended and nobody else had the lock open, so it is gone.
    Invoke-XqAdmin 'helper after install ended' @{StartService=1} 'Start'
    # An abandoned lock, met first by install.ps1 and then by the helper alone: both take it over.
    Test-XqAbandonedLock { Test-XqInstall 'abandoned lock' @{StartService=$true} 'Probe,StopTray,Start,Tray,Status' }
    Test-XqAbandonedLock { Invoke-XqAdmin 'abandoned lock, helper' @{StartService=1} 'Start' }
    if (Test-XqLockOpen) { throw 'Install lock left open after the helper ended' }
    $sim.Service = 'Running'
    if ([IO.File]::ReadAllText($config) -cne $settings -or [IO.File]::ReadAllText("$config.bak") -ne 'prior backup') {
        throw 'A refused install changed config or backup'
    }
    Write-Output 'PASS bracketed cache folder, refusal while another elevated install runs, abandoned install lock'

    $trayDeployed = Join-Path $env:LOCALAPPDATA 'xq-wintun\xq-tun-tray.exe'
    [IO.File]::WriteAllText($deployed, 'pre-uac-script')
    [IO.File]::WriteAllText($slotExe, 'pre-uac-slot')
    $preExeHash = (Get-FileHash -LiteralPath $exe).Hash
    $preTrayHash = (Get-FileHash -LiteralPath $trayDeployed).Hash
    $sim.SaveDuringInstall = $true
    Test-XqInstall 'concurrent save, keep config' @{} 'Probe,StopTray,Tray' '预检后'
    if ([IO.File]::ReadAllText($deployed) -cne 'pre-uac-script' -or [IO.File]::ReadAllText($slotExe) -cne 'pre-uac-slot' -or
        (Get-FileHash -LiteralPath $exe).Hash -ne $preExeHash -or (Get-FileHash -LiteralPath $trayDeployed).Hash -ne $preTrayHash) {
        throw 'Failed/cancelled elevation left half-upgraded launcher, tray or control script on disk'
    }
    if (Get-ChildItem -LiteralPath (Split-Path -Parent $exe) -Filter '.stage-*' -ErrorAction SilentlyContinue) {
        throw 'Temporary staging directory left behind after failed elevation'
    }
    $sim.Host = '127.0.0.1'
    Test-XqInstall 'concurrent save' @{ResetConfig=$true; ProxyPort=16789} 'Probe,StopTray,Tray' '预检后'
    if ([IO.File]::ReadAllText($config) -cne "$custom  " -or [IO.File]::ReadAllText("$config.bak") -ne 'prior backup') {
        throw 'Install overwrote a concurrent save'
    }
    $sim.SaveDuringInstall = $false
    Write-Output 'PASS scripts-only update, admin MSI re-verification, atomic post-UAC commit and changed config between preflight and elevation'

    [IO.File]::WriteAllText($config, 'broken JSON')
    Test-XqInstall 'broken' @{} '' '-ResetConfig'
    $sim.Port = 3066
    Test-XqInstall 'reset running' @{ResetConfig=$true; StartService=$true} 'Probe,StopTray,Restart,Tray,Status'
    if ([IO.File]::ReadAllText("$config.bak") -ne 'broken JSON') { throw 'Bad config not backed up' }
    $sim.Service = 'Stopped'
    $sim.Tray = $false
    $sim.Port = 16880
    Test-XqInstall 'reset stopped' @{ResetConfig=$true; ProxyPort=16880} 'Probe,Tray,Status'
    Test-XqInstall 'explicit start' @{StartService=$true} 'Probe,Start,Tray,Status'
    $sim.Tray = $true
    $sim.FailRestart = $true
    $sim.Port = 3066
    Test-XqInstall 'restart failed' @{ResetConfig=$true} 'Probe,StopTray,Restart,Tray' '未确认.*\.bak'
    if ([IO.File]::ReadAllText("$config.bak") -notmatch ':16880' -or [IO.File]::ReadAllText($config) -notmatch ':3066') {
        throw 'Restart failure did not leave both new config and recovery copy'
    }
    $sim.FailRestart = $false
    if ($isAdmin) {
        # An administrator runs install-admin.ps1 in-process, so there is no UAC child to crash.
        Write-Output 'SKIP admin crash fallback (running as administrator, the UAC branch is not used)'
    } else {
        $sim.CrashAdmin = $true
        Test-XqInstall 'admin crash fallback' @{ResetConfig=$true} 'Probe,StopTray,Tray' 'exit code 23.*\.bak'
        $sim.CrashAdmin = $false
    }
    if (Get-ChildItem -LiteralPath $cache -Filter 'install-admin-*.err') { throw 'Elevated error file left behind' }
    Write-Output 'PASS refusal on bad config, reset, stopped and running service, failed reload with backup and tray recovery'
} finally {
    foreach ($key in $old.Keys) { [Environment]::SetEnvironmentVariable($key, ($old[$key] ?? [NullString]::Value)) }
    try { if ([IO.Directory]::Exists($root)) { Remove-Item -LiteralPath $root -Recurse -Force } }
    finally {
        if ($ownsTestLock) { $testLock.ReleaseMutex() }
        if ($testLock) { $testLock.Dispose() }
    }
}
