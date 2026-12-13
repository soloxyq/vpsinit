# PowerShell 7 ($PROFILE) 模板：UTF-8、oh-my-posh(可选)、共享代理配置、Codex CLI 和 daemon 更新
# 部署路径: Documents\PowerShell\Microsoft.PowerShell_profile.ps1

# PowerShell UTF-8 编码配置 - 极简版
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::InputEncoding = [System.Text.Encoding]::UTF8
chcp 65001 | Out-Null

# oh-my-posh (可选): winget/MSIX 主题路径带版本号(升级后会变)，按需自愈重新解析并持久化
if (-not $env:POSH_THEMES_PATH -or -not (Test-Path (Join-Path $env:POSH_THEMES_PATH 'paradox.omp.json'))) {
    $ompRoot = (Get-AppxPackage -Name 'ohmyposh.cli' -ErrorAction SilentlyContinue).InstallLocation
    if ($ompRoot) {
        $env:POSH_THEMES_PATH = Join-Path $ompRoot 'themes'
        [Environment]::SetEnvironmentVariable('POSH_THEMES_PATH', $env:POSH_THEMES_PATH, 'User')
    }
}
if ($env:POSH_THEMES_PATH -and (Test-Path (Join-Path $env:POSH_THEMES_PATH 'paradox.omp.json'))) {
    oh-my-posh init pwsh --config "$env:POSH_THEMES_PATH\paradox.omp.json" | Invoke-Expression
}

if ($env:TERM_PROGRAM -eq "kiro") { . "$(kiro --locate-shell-integration-path pwsh)" }

# 加载与 Windows PowerShell 5.1 共用的快捷函数和代理配置
. (Join-Path $PSScriptRoot "xq_common.ps1")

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

    function Get-XqCodexVersion([string]$Path) {
        if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
        $output = & $Path --version
        if ($LASTEXITCODE -ne 0 -or $output -isnot [string] -or $output -notmatch '^codex-cli (\S+)$') {
            throw "无法读取版本，请检查 $Path"
        }
        return [semver]$Matches[1]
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
        $savedEnv = @{}
        try {
            try {
                Invoke-WebRequest -Uri "https://releases.openai.com/codex/install.ps1" -OutFile $installer -Proxy $proxy -TimeoutSec 60
            } catch {
                Invoke-WebRequest -Uri "https://github.com/openai/codex/releases/latest/download/install.ps1" -OutFile $installer -Proxy $proxy -TimeoutSec 60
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
            & "$PSHOME\pwsh.exe" -NoLogo -NoProfile -NonInteractive -File $installer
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
    $cliLatest = [semver]$npmVersion
    try {
        $release = Invoke-RestMethod -Uri "https://releases.openai.com/codex/channels/latest" -Proxy $proxy -TimeoutSec 15
    } catch {
        $release = Invoke-RestMethod -Uri "https://api.github.com/repos/openai/codex/releases/latest" -Proxy $proxy -TimeoutSec 15
    }
    if ($release.tag_name -notmatch '^rust-v(\d+\.\d+\.\d+)$') { throw "无法识别 daemon 稳定版版本号" }
    $daemonLatest = [semver]$Matches[1]
    Write-Host "CLI     $($cli ?? '未安装')    npm 最新版 $cliLatest"
    Write-Host "daemon  $($daemon ?? '未安装')    官方稳定版 $daemonLatest"

    if (-not $Check -and $cli -lt $cliLatest) {
        Write-Host "正在更新 @openai/codex 到 $cliLatest ..."
        npm.cmd install -g "@openai/codex@$cliLatest" @npmProxy
        if ($LASTEXITCODE -ne 0) { throw "npm 更新失败，已停止后续操作。" }
        $cli = Get-XqCodexVersion $codex
        if ($cli -ne $cliLatest) { throw "CLI 更新后版本不符，请检查 $codex" }
    }
    if (-not $Check -and $daemon -lt $daemonLatest) {
        Write-Host "正在更新 daemon 到稳定版 $daemonLatest ..."
        Install-XqCodexDaemon
        $daemon = Get-XqCodexVersion $daemonExe
        if ($daemon -lt $daemonLatest) { throw "daemon 更新后版本校验失败，请检查 $daemonExe" }
    }

    # daemon 未启动时，version 可能无法连接控制套接字。不要为查版本自动启动它。
    if (-not $cli -or -not $daemon) { return }
    $state = & $codex app-server daemon version 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "CLI $cli | daemon 已安装 $daemon，未能连接 daemon，可能尚未启动。"
        return
    }
    $state = $state | ConvertFrom-Json
    if ($state.status -ne "running") {
        if ($state.status -notin "notRunning", "stopped") { throw "无法识别 daemon 运行状态" }
        Write-Host "CLI $cli | daemon 已安装 $daemon，当前未运行"
        return
    }
    if (-not $state.appServerVersion) { throw "无法读取运行中的 daemon 版本" }
    if (-not $Check -and [semver]$state.appServerVersion -lt $daemon) {
        $answer = Read-Host "daemon 正在运行 $($state.appServerVersion)，重启到 $daemon 可能中断任务。现在重启吗？[y/N]"
        if ($answer -notmatch '^y(es)?$') {
            Write-Warning "CLI $cli | daemon 已安装 $daemon，暂未重启。稍后可再次运行 xq_codex_update。"
            return
        }
        & $codex app-server daemon restart | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "daemon 重启失败" }
        $state = & $codex app-server daemon version | ConvertFrom-Json
        if ($LASTEXITCODE -ne 0 -or $state.status -ne "running" -or $state.appServerVersion -ne "$daemon") {
            throw "daemon 重启后未能确认新版本 $daemon 正在运行"
        }
    }
    Write-Host "CLI $cli | daemon 已安装 $daemon | 正在运行 $($state.appServerVersion)" -ForegroundColor Green
}
