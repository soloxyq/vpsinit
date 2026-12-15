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
    $sim.Service = 'Running'
}
function Restart-Service($Name, [switch]$Force) {
    if ($Name -ne 'ProxiFyreService') { throw "Unexpected service $Name" }
    $events.Add('Restart')
    if ($sim.FailRestart) { throw 'Simulated restart failure' }
}
function Stop-Service { throw 'Unexpected Stop-Service' }
function Get-Process($Name) {
    if ($Name -ne 'xq-tun-run') { throw "Unexpected process query $Name" }
    if ($sim.LauncherRunning) { [pscustomobject]@{Path=$exe} }
}
function Stop-Process($InputObject, [switch]$Force) {
    if ($InputObject -ne $fakeTray) { throw 'Unexpected Stop-Process' }
    if ($sim.SaveDuringInstall) { [IO.File]::AppendAllText($config, ' ') }
    $events.Add('StopTray')
}
function Start-Process($FilePath, $ArgumentList, $Verb, $WindowStyle, [switch]$Wait, [switch]$PassThru) {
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
    if ($ArgumentList -match 'ProxiFyre-') {
        $events.Add('MSI')
        if ($sim.MsiDeletes) { [IO.File]::Delete($config) } else { [IO.File]::WriteAllText($config, 'MSI defaults') }
        if ($sim.MsiStops) { $sim.Service = 'Stopped' }
        return [pscustomobject]@{ExitCode=$sim.MsiExit}
    }
    [pscustomobject]@{ExitCode=0}
}
function Invoke-WebRequest($Uri, $OutFile, $Proxy) {
    if ($Proxy -ne "socks5://$($sim.Host):$($sim.Port)") { throw "Wrong download proxy $Proxy" }
    [IO.File]::WriteAllBytes($OutFile, [byte[]]::new($pkg.Bytes))
}
function Get-FileHash($LiteralPath, $Algorithm) {
    if ($LiteralPath -match '\.msi(\.part)?$') { return @{Hash=$pkg.Sha256} }
    Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath $LiteralPath
}
function Get-AuthenticodeSignature { @{Status='Valid'} }
function Get-ItemProperty { @{Release=533509} }
function Get-Item($LiteralPath) {
    if ($LiteralPath -eq (Join-Path $pfDir 'ProxiFyre.exe')) { return @{VersionInfo=@{FileVersion='2.10.0'}} }
    if ($LiteralPath -like '*.dll') { return @{VersionInfo=@{FileVersion='14.44.35211.0'}} }
    Microsoft.PowerShell.Management\Get-Item -LiteralPath $LiteralPath
}

function Test-XqInstall($label, $params, $expected, $errorPattern) {
    $events.Clear()
    $failure = $null
    try { & $installer -CacheDir $cache @params 6>$null }
    catch { $failure = $_.Exception.Message }
    if (($events -join ',') -ne $expected -or ($errorPattern -and $failure -notmatch $errorPattern) -or
        ($failure -and -not $errorPattern)) {
        throw "$label events=$($events -join ',') error=$failure"
    }
}
try {
    $null = [IO.Directory]::CreateDirectory($root)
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
    [IO.File]::Delete($exe)
    $sim.Host = 'proxy.test'
    $sim.Port = 16789
    $sim.Tray = $true
    $sim.Service = 'Running'
    # A running launcher locks the exe that is about to be recompiled.
    $sim.LauncherRunning = $true
    Test-XqInstall 'launcher in use' @{Check=$true} '' '\[TUN\]'
    $sim.LauncherRunning = $false
    Test-XqInstall 'reinstall' @{} 'Probe,StopTray,MSI,Restart,Tray,Status'
    if ([IO.File]::ReadAllText($config) -cne $custom -or [IO.File]::ReadAllText("$config.bak") -ne 'prior backup' -or
        [IO.File]::ReadAllText("$deployed.bak") -ne 'old script' -or (Get-FileHash $deployed).Hash -ne (Get-FileHash $control).Hash) {
        throw 'Reinstall lost settings, backup or control script'
    }
    Test-XqInstall 'port conflict' @{ProxyPort=16789} '' '-ResetConfig'
    Test-XqInstall 'host conflict' @{ProxyHost='localhost'} '' '-ResetConfig'
    $sim.MsiExit = 1603
    Test-XqInstall 'failed MSI' @{} 'Probe,StopTray,MSI,Tray' '1603'
    if ([IO.File]::ReadAllText($config) -cne $custom) { throw 'MSI failure lost settings' }
    $sim.MsiExit = 0
    $sim.MsiDeletes = $true
    $sim.MsiStops = $true
    Test-XqInstall 'MSI removed config and stopped service' @{} 'Probe,StopTray,MSI,Start,Tray,Status'
    if ([IO.File]::ReadAllText($config) -cne $custom) { throw 'Config removed by MSI was not restored' }
    $sim.MsiDeletes = $false
    $sim.MsiStops = $false
    Write-Output 'PASS preserve custom endpoint, launcher in use, missing launcher, script backup, option conflicts and MSI recovery'

    [IO.File]::WriteAllText((Join-Path $pfDir 'ProxiFyre.exe'), '')
    $before = [IO.File]::GetLastWriteTimeUtc($config)
    Test-XqInstall 'scripts only' @{} 'Probe,StopTray,Tray,Status'
    if ([IO.File]::GetLastWriteTimeUtc($config) -ne $before -or [IO.File]::ReadAllText("$config.bak") -ne 'prior backup') {
        throw 'Updating only scripts modified config or backup'
    }
    $sim.SaveDuringInstall = $true
    Test-XqInstall 'concurrent save, keep config' @{} 'Probe,StopTray,Tray' '预检后'
    $sim.Host = '127.0.0.1'
    Test-XqInstall 'concurrent save' @{ResetConfig=$true; ProxyPort=16789} 'Probe,StopTray,Tray' '预检后'
    if ([IO.File]::ReadAllText($config) -cne "$custom  " -or [IO.File]::ReadAllText("$config.bak") -ne 'prior backup') {
        throw 'Install overwrote a concurrent save'
    }
    $sim.SaveDuringInstall = $false
    Write-Output 'PASS scripts-only update and changed config between preflight and elevation'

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
    Remove-Item -LiteralPath $root -Recurse -Force
}
