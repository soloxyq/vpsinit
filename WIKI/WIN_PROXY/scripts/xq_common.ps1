# PowerShell 7 与 Windows PowerShell 5.1 共用的本地代理配置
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
