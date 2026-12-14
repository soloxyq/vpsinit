# PowerShell 7 与 Windows PowerShell 5.1 共用的代理配置与 Codex 更新命令
# 修改端口只需改下方 $XqProxyPort；本文件须以 UTF-8 with BOM 保存以兼容 Windows PowerShell 5.1

# 本地代理 (Karing)，xq_setproxy / xq_proxyon / xq_codex_update 共用
$XqProxyHost = "127.0.0.1"
$XqProxyPort = 3066
$XqNoProxy   = "127.0.0.1,localhost,::1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12"

function xq_setproxy {
    param(
        [string]$proxyHost = $XqProxyHost,
        [int]$proxyPort = $XqProxyPort,
        [switch]$quiet
    )
    # Windows 环境变量名不区分大小写，程序读 http_proxy 等小写名时拿到的就是这几个变量
    $proxy = "http://$proxyHost`:$proxyPort"
    $env:HTTP_PROXY         = $proxy
    $env:HTTPS_PROXY        = $proxy
    $env:ALL_PROXY          = $proxy
    $env:NO_PROXY           = $XqNoProxy
    if (-not $quiet) { Write-Host "Proxy set to $proxy" }
}

function xq_unsetproxy {
    param([switch]$quiet)
    foreach ($name in "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY") {
        Remove-Item "Env:\$name" -ErrorAction SilentlyContinue
    }
    if (-not $quiet) { Write-Host "Proxy unset" }
}

function xq_proxyon {
    param(
        [string]$proxyHost = $XqProxyHost,
        [int]$proxyPort = $XqProxyPort
    )

    # 1. 记下开启前的时区和语言，供 xq_proxyoff 还原 (重复执行时保留最初的值)
    if (-not $global:XqSavedEnv) {
        $global:XqSavedEnv = @{
            TZ        = $env:TZ
            Culture   = [System.Threading.Thread]::CurrentThread.CurrentCulture
            UICulture = [System.Threading.Thread]::CurrentThread.CurrentUICulture
        }
    }

    # 2. 局部时区设置 (仅对当前窗口启动的程序生效，不影响 Windows 全局)
    # 用 POSIX 写法: Node/Bun 和 Python、git 等原生程序都能正确识别；IANA 写法会被后者当成 UTC
    $env:TZ = "PST8PDT"

    # 3. 局部语言环境设置 (只影响当前 PowerShell 窗口自身的显示，Claude Code 等子程序不受影响)
    [System.Threading.Thread]::CurrentThread.CurrentCulture = [System.Globalization.CultureInfo]::GetCultureInfo("en-US")
    [System.Threading.Thread]::CurrentThread.CurrentUICulture = [System.Globalization.CultureInfo]::GetCultureInfo("en-US")

    # 4. 局部代理环境变量设置 (含不代理名单，仅对当前窗口生效)
    xq_setproxy -proxyHost $proxyHost -proxyPort $proxyPort -quiet

    Write-Host "[OK] 当前窗口已开启 Claude Code 专属环境 -> $env:HTTPS_PROXY" -ForegroundColor Green
    Write-Host "     (时区已隐式设为美区，右下角系统时间不受影响)" -ForegroundColor Gray
}

function xq_proxyoff {
    # 清除代理变量，并把时区和语言还原成 xq_proxyon 之前的设置
    xq_unsetproxy -quiet
    if ($global:XqSavedEnv) {
        $env:TZ = $global:XqSavedEnv.TZ
        [System.Threading.Thread]::CurrentThread.CurrentCulture = $global:XqSavedEnv.Culture
        [System.Threading.Thread]::CurrentThread.CurrentUICulture = $global:XqSavedEnv.UICulture
        Remove-Variable -Name XqSavedEnv -Scope Global
    } else {
        Remove-Item Env:\TZ -ErrorAction SilentlyContinue
    }

    Write-Host "[OK] 当前窗口的高级代理环境已安全关闭并清理。" -ForegroundColor Yellow
}

function xq_codex_update {
    # 在 PowerShell 5.1 / 7 下经现有代理分别更新 npm CLI 与稳定版 daemon。
    [CmdletBinding()]
    param(
        [string]$proxyHost = $XqProxyHost,
        [int]$proxyPort = $XqProxyPort,
        [switch]$Check
    )
    $ErrorActionPreference = "Stop"
    $ProgressPreference = "SilentlyContinue"
    $PSNativeCommandUseErrorActionPreference = $false
    $proxy = "http://$($proxyHost):$proxyPort"
    $npmProxy = @("--proxy=$proxy", "--https-proxy=$proxy")
    $codexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE ".codex" }
    $daemonRoot = Join-Path $codexHome "packages\app-server-daemon"
    $daemonExe = Join-Path $daemonRoot "current\bin\codex.exe"

    function ConvertTo-XqSemVer([string]$Text) {
        if ($Text -notmatch '^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$') {
            throw "无效的语义化版本号: $Text"
        }
        return [pscustomobject]@{
            Major = [int]$Matches[1]
            Minor = [int]$Matches[2]
            Patch = [int]$Matches[3]
            Pre   = $(if ($Matches[4]) { $Matches[4] } else { $null })
            Raw   = $Text
        }
    }

    function Compare-XqSemVer($Left, $Right) {
        if ($null -eq $Left -and $null -eq $Right) { return 0 }
        if ($null -eq $Left) { return -1 }
        if ($null -eq $Right) { return 1 }
        foreach ($field in "Major", "Minor", "Patch") {
            if ($Left.$field -ne $Right.$field) {
                return $Left.$field.CompareTo($Right.$field)
            }
        }
        if (-not $Left.Pre -and -not $Right.Pre) { return 0 }
        if (-not $Left.Pre) { return 1 }
        if (-not $Right.Pre) { return -1 }
        $lParts = $Left.Pre.Split(".")
        $rParts = $Right.Pre.Split(".")
        $len = [Math]::Min($lParts.Length, $rParts.Length)
        for ($i = 0; $i -lt $len; $i++) {
            $lp = $lParts[$i]; $rp = $rParts[$i]
            if ($lp -ceq $rp) { continue }
            $lNum = $lp -match '^\d+$'; $rNum = $rp -match '^\d+$'
            if ($lNum -and $rNum) { return ([long]$lp).CompareTo([long]$rp) }
            if ($lNum) { return -1 }
            if ($rNum) { return 1 }
            return [StringComparer]::Ordinal.Compare($lp, $rp)
        }
        return $lParts.Length.CompareTo($rParts.Length)
    }

    function Get-XqCodexVersion([string]$Path) {
        if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
        $output = & $Path --version
        if ($LASTEXITCODE -ne 0 -or $output -isnot [string] -or $output -notmatch '^codex-cli (\S+)$') {
            throw "无法读取版本，请检查 $Path"
        }
        return (ConvertTo-XqSemVer $Matches[1])
    }

    function Format-XqDiagnostic([string]$Message) {
        # 先合并多行并隐藏从凭据标记开始的内容，最后再限制显示长度。
        $text = $Message -replace '\x1b\[[0-?]*[ -/]*[@-~]', ''
        $text = ($text -replace '[\s\p{Cc}\p{Cf}]+', ' ').Trim()
        $sensitive = 'authorization|bearer\b|basic\s+|cookie|token|api[-_ ]?key|secret|passw(?:or)?d|\bpwd\b|sk-[a-z0-9]|-----BEGIN |(?:[a-z][a-z0-9+.-]{0,15})?://|\?'
        $text = $text -replace "(?:$sensitive).*", '[已脱敏]'
        if ($text.Length -gt 240) { return $text.Substring(0, 240) + "…" }
        return $text
    }

    function Get-XqDaemonLatest {
        $sources = [ordered]@{
            OpenAI = "https://releases.openai.com/codex/channels/latest"
            GitHub = "https://api.github.com/repos/openai/codex/releases/latest"
        }
        $component = '(?:0|[1-9][0-9]*)'
        $failures = @()
        foreach ($source in $sources.Keys) {
            try {
                $release = Invoke-RestMethod -Uri $sources[$source] -Proxy $proxy -TimeoutSec 15 -UseBasicParsing
                if ($release -is [array] -or $release.tag_name -isnot [string] -or
                    $release.tag_name -cnotmatch "^rust-v($component\.$component\.$component)\z") {
                    throw "缺少有效的稳定版 tag_name"
                }
                return (ConvertTo-XqSemVer $Matches[1])
            } catch {
                $failures += "$source $(Format-XqDiagnostic $_.Exception.Message)"
            }
        }
        throw "查询 daemon 稳定版失败。$($failures -join ' | ')"
    }

    function Write-XqVersionStatus($Name, $Local, $Latest) {
        $comparison = Compare-XqSemVer $Local $Latest
        if (-not $Local) {
            Write-Host "$Name  未安装 → $($Latest.Raw)  [可安装]" -ForegroundColor Yellow
        } elseif ($comparison -lt 0) {
            Write-Host "$Name  $($Local.Raw) → $($Latest.Raw)  [可更新]" -ForegroundColor Yellow
        } elseif ($comparison -gt 0) {
            Write-Host "$Name  $($Local.Raw)  [本地较新，发布版 $($Latest.Raw)]" -ForegroundColor Gray
        } else {
            Write-Host "$Name  $($Local.Raw)  [已是最新]" -ForegroundColor Green
        }
    }

    function Invoke-XqDaemonCommand([string]$Action) {
        # 5.1 下重定向的 stderr 会受 Stop 影响。保留类型，只有 stdout 字符串参与 JSON 解析。
        $savedPreference = $ErrorActionPreference
        try {
            $ErrorActionPreference = "Continue"
            $output = & $codex app-server daemon $Action 2>&1
            $exitCode = $LASTEXITCODE
        } catch {
            throw (Format-XqDiagnostic $_.Exception.Message)
        } finally {
            $ErrorActionPreference = $savedPreference
        }
        if ($exitCode -ne 0) {
            $stderr = $output | Where-Object { $_ -is [System.Management.Automation.ErrorRecord] }
            $detail = Format-XqDiagnostic ($stderr -join "`n")
            $reason = "退出码 $exitCode"
            if ($detail) { $reason += "，$detail" }
            throw $reason
        }
        return (($output | Where-Object { $_ -is [string] }) -join "`n")
    }

    function Get-XqCodexDaemonState([switch]$AfterRestart) {
        try {
            $json = Invoke-XqDaemonCommand version
        } catch {
            if ($AfterRestart) { throw "daemon 重启后状态查询失败，$($_.Exception.Message)" }
            Write-Warning "daemon 状态查询失败，运行状态未知。$($_.Exception.Message)"
            return
        }
        try {
            if ($json -notmatch '^\s*\{') { throw "预期 JSON 对象" }
            $state = ConvertFrom-Json -InputObject $json
        } catch {
            throw "无法解析 daemon 返回的 JSON。"
        }
        if ($state.status -isnot [string]) { throw "无法识别 daemon 运行状态" }
        if ($state.status -in "notRunning", "stopped") {
            return [pscustomobject]@{ Running = $false; Version = $null }
        }
        if ($state.status -ne "running") { throw "无法识别 daemon 运行状态" }
        if ($state.appServerVersion -isnot [string]) { throw "无法读取运行中的 daemon 版本" }
        try { $version = ConvertTo-XqSemVer $state.appServerVersion }
        catch { throw "运行中的 daemon 版本格式无效" }
        return [pscustomobject]@{ Running = $true; Version = $version }
    }

    function Install-XqCodexDaemon {
        $pwshExe = if ($PSVersionTable.PSEdition -eq "Core") {
            Join-Path $PSHOME "pwsh.exe"
        } else {
            $cmd = Get-Command -Name "pwsh.exe" -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($cmd) { $cmd.Source } else { $null }
        }
        if (-not $pwshExe -or -not (Test-Path -LiteralPath $pwshExe -PathType Leaf)) {
            throw "安装 daemon 需要 PowerShell 7 (pwsh.exe)，请先安装 PowerShell 7。"
        }

        # 官方安装器也会加锁。若自动更新器正在写入，保留它的进程和临时文件。
        $lockPath = Join-Path $daemonRoot "install.lock"
        if (Test-Path -LiteralPath $lockPath) {
            try { [IO.File]::Open($lockPath, "Open", "ReadWrite", "None").Dispose() }
            catch { throw "无法获取 daemon 安装锁，请稍后重试。$lockPath" }
        }
        $current = Get-Item -LiteralPath (Join-Path $daemonRoot "current") -Force -ErrorAction SilentlyContinue
        $fromRelease = if ($current -and $current.Target) { Split-Path -Leaf (@($current.Target)[0]) }
        $installer = Join-Path ([IO.Path]::GetTempPath()) "xq-codex-$([guid]::NewGuid()).ps1"
        $savedEnv = @{}
        try {
            try {
                Invoke-WebRequest -Uri "https://releases.openai.com/codex/install.ps1" -OutFile $installer -Proxy $proxy -TimeoutSec 60 -UseBasicParsing
            } catch {
                Invoke-WebRequest -Uri "https://github.com/openai/codex/releases/latest/download/install.ps1" -OutFile $installer -Proxy $proxy -TimeoutSec 60 -UseBasicParsing
            }
            $signature = Get-AuthenticodeSignature -LiteralPath $installer
            if ($signature.Status -ne "Valid" -or $signature.SignerCertificate.Subject -notmatch '(?:^|,\s*)CN="?OpenAI(?: OpCo)?, LLC"?(?:,|$)') {
                throw "安装脚本未通过 OpenAI 签名校验，已停止。"
            }
            # 保留 latest 自动更新通道。用独立的 pwsh 7 进程运行已验签的脚本。
            $installerEnv = @{
                CODEX_HOME                    = $codexHome
                CODEX_RELEASE                 = "latest"
                CODEX_NON_INTERACTIVE         = "1"
                CODEX_INSTALL_DAEMON_ONLY     = "1"
                CODEX_INSTALL_DEFER_SELECTION = "0"
                CODEX_INSTALL_IF_LATEST       = "0"
                CODEX_INSTALL_IF_CURRENT      = $(if ($fromRelease) { "1" } else { "0" })
                CODEX_UPDATE_FROM_RELEASE     = $fromRelease
                CODEX_MANAGED_BY_NPM          = "1"
                CODEX_MANAGED_PACKAGE_ROOT    = Join-Path $prefix "node_modules\@openai\codex"
                HTTP_PROXY                    = $proxy
                HTTPS_PROXY                   = $proxy
                ALL_PROXY                     = $proxy
                NO_PROXY                      = $XqNoProxy
            }
            foreach ($name in $installerEnv.Keys) {
                $savedEnv[$name] = [Environment]::GetEnvironmentVariable($name)
                [Environment]::SetEnvironmentVariable($name, $installerEnv[$name])
            }
            & $pwshExe -NoLogo -NoProfile -NonInteractive -File $installer
            if ($LASTEXITCODE -ne 0) { throw "daemon 安装失败，退出码 $LASTEXITCODE" }
        } finally {
            foreach ($name in $savedEnv.Keys) { [Environment]::SetEnvironmentVariable($name, $savedEnv[$name]) }
            Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
        }
    }

    $tcp = [Net.Sockets.TcpClient]::new()
    try { $reachable = $tcp.ConnectAsync($proxyHost, $proxyPort).Wait(2000) } catch { $reachable = $false } finally { $tcp.Dispose() }
    if (-not $reachable) { throw "无法连接代理 $proxy，请先启动 Karing 或检查代理端口。" }

    # npm 与 daemon 分别发布，分别查询，避免重复安装或降级。
    $prefix = npm.cmd prefix -g
    if ($LASTEXITCODE -ne 0 -or $prefix -isnot [string] -or -not $prefix) { throw "获取 npm 全局目录失败" }
    $codex = Join-Path $prefix "codex.cmd"
    $cli = Get-XqCodexVersion $codex
    $daemon = Get-XqCodexVersion $daemonExe
    $npmVersion = npm.cmd view -g '@openai/codex@latest' version @npmProxy
    if ($LASTEXITCODE -ne 0 -or $npmVersion -isnot [string] -or $npmVersion -notmatch '^\d+\.\d+\.\d+$') { throw "查询 npm 最新版本失败" }
    $cliLatest = ConvertTo-XqSemVer $npmVersion
    $daemonLatest = Get-XqDaemonLatest

    if (-not $Check -and (Compare-XqSemVer $cli $cliLatest) -lt 0) {
        Write-Host "正在更新 @openai/codex 到 $($cliLatest.Raw) ..."
        npm.cmd install -g "@openai/codex@$($cliLatest.Raw)" @npmProxy
        if ($LASTEXITCODE -ne 0) { throw "npm 更新失败，已停止后续操作。" }
        $cli = Get-XqCodexVersion $codex
        if ((Compare-XqSemVer $cli $cliLatest) -ne 0) { throw "CLI 更新后版本不符，请检查 $codex" }
    }
    if (-not $Check -and (Compare-XqSemVer $daemon $daemonLatest) -lt 0) {
        Write-Host "正在更新 daemon 到稳定版 $($daemonLatest.Raw) ..."
        Install-XqCodexDaemon
        $daemon = Get-XqCodexVersion $daemonExe
        if ((Compare-XqSemVer $daemon $daemonLatest) -lt 0) { throw "daemon 更新后版本校验失败，请检查 $daemonExe" }
    }

    Write-XqVersionStatus "CLI   " $cli $cliLatest
    Write-XqVersionStatus "daemon" $daemon $daemonLatest

    # 检查版本不自动启动 daemon。运行版本只与已安装版本比较。
    if (-not $cli -or -not $daemon) { return }
    $state = Get-XqCodexDaemonState
    if (-not $state) { return }
    if (-not $state.Running) {
        Write-Host "daemon  [未运行]" -ForegroundColor Gray
        return
    }

    $comparison = Compare-XqSemVer $state.Version $daemon
    if ($comparison -gt 0) {
        Write-Host "运行中  $($state.Version.Raw)  [高于已安装版本]" -ForegroundColor Yellow
        return
    }
    if ($comparison -lt 0) {
        Write-Host "运行中  $($state.Version.Raw) → $($daemon.Raw)  [待重启]" -ForegroundColor Yellow
        if ($Check) { return }
        $answer = Read-Host "重启 daemon 可能中断任务。现在重启吗？[y/N]"
        if ($answer -notmatch '^y(es)?$') {
            Write-Warning "daemon 暂未重启。稍后可再次运行 xq_codex_update。"
            return
        }
        try { $null = Invoke-XqDaemonCommand restart }
        catch { throw "daemon 重启失败，$($_.Exception.Message)" }
        $state = Get-XqCodexDaemonState -AfterRestart
        if (-not $state.Running) { throw "daemon 重启后未运行" }
        if ($state.Version.Raw -cne $daemon.Raw) {
            throw "daemon 重启后版本不符，预期 $($daemon.Raw)，实际 $($state.Version.Raw)"
        }
    }
    Write-Host "运行中  $($state.Version.Raw)  [正常运行]" -ForegroundColor Green
}
