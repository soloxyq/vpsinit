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
    Test-XqConfigCase 'malformed apps' $false { $rule.appNames = 'foo.exe' }
    Test-XqConfigCase 'invalid app entry' $false { $rule.appNames = @(1) }
    Test-XqConfigCase 'missing launcher' $false { $rule.appNames = @('C:\[Dev]\Other App.exe') } -Repair
    Test-XqConfigCase 'empty apps' $false { $rule.appNames = @() } -Repair
    Test-XqConfigCase 'missing apps' $false { $rule.Remove('appNames') } -Repair
}
