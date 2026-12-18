#requires -Version 7.3
# 安装、卸载共用。子进程只向调用者预建的本机管道报告错误。
function New-XqSetupPipeWriterRule([Security.Principal.SecurityIdentifier]$Sid) {
    # 其他管理员账户没有当前用户的完全控制权限，Connect 还需要读取管道属性。
    [IO.Pipes.PipeAccessRule]::new($Sid, 'Write, ReadAttributes, ReadPermissions, Synchronize', 'Allow')
}

function Invoke-XqSetupAdmin {
    param([Parameter(Mandatory)][string]$Command, [string]$FailureHint)
    Set-StrictMode -Off

    if (([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        & ([scriptblock]::Create($Command))
        return
    }

    $name = 'XqSetup-' + [guid]::NewGuid().ToString('N')
    $wrapped = @"
`$ErrorActionPreference = 'Stop'
try {
$Command
} catch {
    `$message = `$_.Exception.Message
    try {
        `$client = [IO.Pipes.NamedPipeClientStream]::new('.', '$name', 'Out', 'None', 'Anonymous')
        `$client.Connect(1000)
        `$data = [Text.Encoding]::UTF8.GetBytes(`$message.Substring(0, [Math]::Min(`$message.Length, 16384)))
        `$client.Write(`$data, 0, `$data.Length)
    } catch { } finally { if (`$client) { `$client.Dispose() } }
    throw
}
"@
    $encoded = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($wrapped))
    # 提权者可能使用另一个管理员账户。拒绝网络连接，限制为本机用户与管理员。
    $acl = [IO.Pipes.PipeSecurity]::new()
    $network = [Security.Principal.SecurityIdentifier]::new('S-1-5-2')
    $admins = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
    $acl.AddAccessRule([IO.Pipes.PipeAccessRule]::new($network, 'FullControl', 'Deny'))
    $acl.AddAccessRule([IO.Pipes.PipeAccessRule]::new([Security.Principal.WindowsIdentity]::GetCurrent().User, 'FullControl', 'Allow'))
    $acl.AddAccessRule((New-XqSetupPipeWriterRule $admins))
    $pipe = [IO.Pipes.NamedPipeServerStreamAcl]::Create($name, 'In', 1, 'Byte', 'Asynchronous', 64KB, 0, $acl)
    try {
        $connection = $pipe.WaitForConnectionAsync()
        Write-Host '即将请求管理员权限 (UAC) ...' -ForegroundColor Yellow
        $proc = Start-Process -FilePath "$PSHOME\pwsh.exe" -Verb RunAs -WindowStyle Hidden -Wait -PassThru `
            -ArgumentList '-NoProfile', '-NonInteractive', '-EncodedCommand', $encoded
        if ($proc.ExitCode -ne 0) {
            if ($connection.Wait(1000)) {
                $reader = [IO.StreamReader]::new($pipe, [Text.Encoding]::UTF8)
                try {
                    $detail = $reader.ReadToEndAsync()
                    if ($detail.Wait(1000) -and $detail.Result) { throw $detail.Result }
                } finally { $reader.Dispose() }
            }
            throw "exit code $($proc.ExitCode)$FailureHint"
        }
    } finally { $pipe.Dispose() }
}
