# 加载与 PowerShell 7 共用的代理配置与 Codex 更新命令
# 部署路径: Documents\WindowsPowerShell\Microsoft.PowerShell_profile.ps1 (须以 UTF-8 with BOM 保存)
$xqCommon = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "PowerShell\xq_common.ps1"
if (Test-Path -LiteralPath $xqCommon) {
    . $xqCommon
}
Remove-Variable -Name xqCommon -ErrorAction SilentlyContinue
