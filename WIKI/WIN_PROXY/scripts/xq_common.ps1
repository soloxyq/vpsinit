#requires -Version 7.3
# PowerShell 7 窗口级代理配置与 Codex 更新命令
# 修改端口只需改下方 $XqProxyPort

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
    $env:HTTP_PROXY  = $proxy
    $env:HTTPS_PROXY = $proxy
    $env:ALL_PROXY   = $proxy
    $env:NO_PROXY    = $XqNoProxy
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
    # 在 PowerShell 7 下经现有代理分别更新 npm CLI 与稳定版 daemon。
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

    function ConvertTo-XqCodexVersion($Text, [switch]$Stable) {
        # TryParse 会补齐缺少的版本段、去掉前导零。只接受能原样往返的版本。
        $version = $null
        if ($Text -isnot [string] -or -not [semver]::TryParse($Text, [ref]$version) -or
            -not $Text.Equals($version.ToString())) { return }
        if ($Stable -and ($version.PreReleaseLabel -or $version.BuildLabel)) { return }
        return $version
    }

    function Get-XqCodexVersion([string]$Path) {
        if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
        $output = & $Path --version
        $ver = if ($LASTEXITCODE -eq 0 -and $output -is [string] -and $output -cmatch '\Acodex-cli (\S+)\z') {
            ConvertTo-XqCodexVersion $Matches[1]
        }
        if (-not $ver) { throw "无法读取版本，请检查 $Path" }
        return $ver
    }

    function Format-XqDiagnostic([string]$Message) {
        $text = $Message -replace '\x1b\[[0-?]*[ -/]*[@-~]', ''
        $wrap = '(?:[ \t]*[\r\n]\s*)'
        # 长 URL 可能在 :// 内部、用户信息或路径与 ? 之间多次折行。保留普通词间空格和普通问句。
        # 每段只有一种切分方式（[^/?\s] 与折行互斥），避免长主机名触发指数回溯；scheme 只从一串字符的开头匹配，
        # 串首的数字和 +.-（如 502https:）一并接回。
        $text = $text -replace "(?<![a-zA-Z0-9+.-])([0-9+.-]*[a-zA-Z][a-zA-Z0-9+.-]*):${wrap}?/${wrap}?/", '$1://'
        $text = $text -replace "://${wrap}?[^/?\s]+(?:${wrap}[^/?\s]+)*${wrap}?@", '://[已脱敏]@'
        $text = $text -replace "(?s)(/(?:${wrap})?[^\s/?]*\?)[ \t]*[\r\n].*", '$1[已脱敏]'
        $text = $text -replace '(?s)\?[ \t]*[\r\n]\s*[a-zA-Z0-9_.%-]+=.*', '?[已脱敏]'
        $text = $text -replace '(?s)\?\S+(?:[ \t]*[\r\n].*)?', '?[已脱敏]'
        $text = ($text -replace '[\s\p{Cc}\p{Cf}]+', ' ').Trim()
        # JSON、环境变量及请求头中的凭据可能含空格或换行，隐藏从标记起的余文。
        $field = '(?:authorization|cookie|token|api[-_ ]?key|secret|passw(?:or)?d|pwd)(?:\\?["''])?\s*[:=]'
        $text = $text -replace "(?:$field|\b(?:bearer|basic)\s+|sk-[a-z0-9_-]{6,}|-----BEGIN ).*", '[已脱敏]'
        if ($text.Length -gt 240) { return $text.Substring(0, 240) + "…" }
        return $text
    }

    function Get-XqDaemonLatest {
        $sources = [ordered]@{
            OpenAI = "https://releases.openai.com/codex/channels/latest"
            GitHub = "https://api.github.com/repos/openai/codex/releases/latest"
        }
        $failures = @()
        foreach ($source in $sources.Keys) {
            try {
                $release = Invoke-RestMethod -Uri $sources[$source] -Proxy $proxy -TimeoutSec 15
                $ver = if ($release -isnot [array] -and $release.tag_name -is [string] -and
                    $release.tag_name -cmatch '\Arust-v(\S+)\z') {
                    ConvertTo-XqCodexVersion $Matches[1] -Stable
                }
                if (-not $ver) { throw "缺少有效的稳定版 tag_name" }
                return $ver
            } catch {
                $failures += "$source $(Format-XqDiagnostic $_.Exception.Message)"
            }
        }
        throw "查询 daemon 稳定版失败。$($failures -join ' | ')"
    }

    function Write-XqVersionStatus([string]$Name, [semver]$Local, [semver]$Latest) {
        if (-not $Local) {
            Write-Host "$Name  未安装 → $Latest  [可安装]" -ForegroundColor Yellow
        } elseif ($Local -lt $Latest) {
            Write-Host "$Name  $Local → $Latest  [可更新]" -ForegroundColor Yellow
        } elseif ($Local -gt $Latest) {
            Write-Host "$Name  $Local  [本地较新，发布版 $Latest]" -ForegroundColor Gray
        } else {
            Write-Host "$Name  $Local  [已是最新]" -ForegroundColor Green
        }
    }

    function Invoke-XqDaemonCommand([string]$Action) {
        try {
            $output = & $codex app-server daemon $Action 2>&1
            $exitCode = $LASTEXITCODE
        } catch {
            throw (Format-XqDiagnostic $_.Exception.Message)
        }
        if ($exitCode -ne 0) {
            # stdout 是协议数据。失败时即使没有 stderr，也不回显原始响应。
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
        $version = ConvertTo-XqCodexVersion $state.appServerVersion
        if (-not $version) { throw "运行中的 daemon 版本格式无效" }
        return [pscustomobject]@{ Running = $true; Version = $version }
    }

    function Install-XqCodexDaemon {
        # 官方安装器也会加锁。若自动更新器正在写入，保留它的进程和临时文件。
        $lockPath = Join-Path $daemonRoot "install.lock"
        if (Test-Path -LiteralPath $lockPath) {
            try { [IO.File]::Open($lockPath, "Open", "ReadWrite", "None").Dispose() }
            catch { throw "无法获取 daemon 安装锁，请稍后重试。$lockPath" }
        }
        $current = Get-Item -LiteralPath (Join-Path $daemonRoot "current") -Force -ErrorAction SilentlyContinue
        $fromRelease = if ($current -and $current.Target) { Split-Path -Leaf (@($current.Target)[0]) }
        $installer = Join-Path ([IO.Path]::GetTempPath()) "xq-codex-$([guid]::NewGuid()).ps1"
        $sources = [ordered]@{
            OpenAI = "https://releases.openai.com/codex/install.ps1"
            GitHub = "https://github.com/openai/codex/releases/latest/download/install.ps1"
        }
        $savedEnv = @{}
        try {
            $dlFailures = @()
            $verified = $false
            foreach ($source in $sources.Keys) {
                try {
                    Remove-Item -LiteralPath $installer -Force -ErrorAction SilentlyContinue
                    Invoke-WebRequest -Uri $sources[$source] -OutFile $installer -Proxy $proxy -TimeoutSec 60
                    $signature = Get-AuthenticodeSignature -LiteralPath $installer
                    if ($signature.Status -ne "Valid" -or
                        $signature.SignerCertificate.Subject -notmatch '(?:^|,\s*)CN="?OpenAI(?: OpCo)?, LLC"?(?:,|$)') {
                        throw "安装脚本未通过 OpenAI 签名校验"
                    }
                    $verified = $true
                    break
                } catch {
                    $dlFailures += "$source $(Format-XqDiagnostic $_.Exception.Message)"
                }
            }
            if (-not $verified) {
                throw "下载或校验 daemon 安装脚本失败。$($dlFailures -join ' | ')"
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
                [Environment]::SetEnvironmentVariable($name, ($installerEnv[$name] ?? [NullString]::Value))
            }
            & "$PSHOME\pwsh.exe" -NoLogo -NoProfile -NonInteractive -File $installer
            if ($LASTEXITCODE -ne 0) { throw "daemon 安装失败，退出码 $LASTEXITCODE" }
        } finally {
            foreach ($name in $savedEnv.Keys) {
                [Environment]::SetEnvironmentVariable($name, ($savedEnv[$name] ?? [NullString]::Value))
            }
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
    $cliLatest = if ($LASTEXITCODE -eq 0) { ConvertTo-XqCodexVersion $npmVersion -Stable }
    if (-not $cliLatest) { throw "查询 npm 最新版本失败" }
    $daemonLatest = Get-XqDaemonLatest

    if (-not $Check -and (-not $cli -or $cli -lt $cliLatest)) {
        Write-Host "正在更新 @openai/codex 到 $cliLatest ..."
        npm.cmd install -g "@openai/codex@$cliLatest" @npmProxy
        if ($LASTEXITCODE -ne 0) { throw "npm 更新失败，已停止后续操作。" }
        $cli = Get-XqCodexVersion $codex
        if (-not $cli -or $cli -ne $cliLatest) { throw "CLI 更新后版本不符，请检查 $codex" }
    }
    if (-not $Check -and (-not $daemon -or $daemon -lt $daemonLatest)) {
        Write-Host "正在更新 daemon 到稳定版 $daemonLatest ..."
        Install-XqCodexDaemon
        $daemon = Get-XqCodexVersion $daemonExe
        if (-not $daemon -or $daemon -lt $daemonLatest) { throw "daemon 更新后版本校验失败，请检查 $daemonExe" }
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

    if ($state.Version -gt $daemon) {
        Write-Host "运行中  $($state.Version)  [高于已安装版本]" -ForegroundColor Yellow
        return
    }
    if ($state.Version -lt $daemon) {
        Write-Host "运行中  $($state.Version) → $daemon  [待重启]" -ForegroundColor Yellow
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
        if ("$($state.Version)" -cne "$daemon") {
            throw "daemon 重启后版本不符，预期 $daemon，实际 $($state.Version)"
        }
    }
    Write-Host "运行中  $($state.Version)  [正常运行]" -ForegroundColor Green
}
