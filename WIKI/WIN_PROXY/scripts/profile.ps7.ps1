# PowerShell 7 ($PROFILE) 模板：UTF-8、oh-my-posh(可选)、加载 xq_common.ps1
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

# 加载与 Windows PowerShell 5.1 共用的代理配置与 Codex 更新命令
. (Join-Path $PSScriptRoot "xq_common.ps1")
