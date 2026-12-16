#requires -Version 7.3
<#
.SYNOPSIS
安装或更新 Claude Code 的 codex skill，并检查 Codex CLI 是否可用。

.DESCRIPTION
把本目录下的 codex 文件夹装到 -Destination（默认 ~\.claude\skills\codex）。装好后两边逐个文件一致，
目标里多出的文件不保留；已是最新时什么都不改。

目标已有其他内容时，旧版整个移到 skills 的同级目录 skill-backups（默认 ~\.claude\skill-backups\codex-<时间>-<随机>）。
备份不放在 skills 目录下，免得 Claude Code 把它当成第二个 codex skill 加载。新版先复制到 skill-backups 里核对，
无误才换上去，换上后再核对一次；中途出错或被 Ctrl+C 打断时，撤掉放了一半的新版，把旧版放回原处，放不回时会说出它在哪。
旧版里有文件正被占用时（例如有终端停在这个目录里），报错退出，旧版留在原处。
目标目录里有内容却没有 SKILL.md 时（多半是 -Destination 写错了），脚本不动它，报错退出；空目录直接换掉，不留备份。

然后检查能否找到 Codex CLI、是否已登录、模型目录里有没有默认模型，缺什么只提示，不中断。
带 -Test 时，再对装好的 Invoke-Codex.ps1 跑 tests\run-fake-tests.ps1：用假 codex 运行，不耗 Codex 配额。

“安装 skill”这一步（包括它用到的几个函数）与 devai\agy-skill\install.ps1 逐行相同，只有名字不同：改其中一个时，另一个也照改。

.PARAMETER Destination
skill 的安装目录，默认 ~\.claude\skills\codex。不能为空或只有空格，也不能是盘符或共享的根目录。

.PARAMETER Test
安装后跑回归测试；有测试不通过时退出码为 1。

.EXAMPLE
pwsh -NoProfile -File .\devai\codex-skill\install.ps1 -Test
#>
param(
    # 空字符串会被解释成当前位置，所以不接受。
    [ValidateNotNullOrEmpty()]
    [string]$Destination = (Join-Path $HOME '.claude\skills\codex'),
    [switch]$Test
)
$ErrorActionPreference = 'Stop'

# 相对路径 -> SHA-256，只含文件。
function Get-SkillTree([string]$Root) {
    $tree = @{}
    if (Test-Path -LiteralPath $Root -PathType Container) {
        $full = (Resolve-Path -LiteralPath $Root).ProviderPath.TrimEnd('\')
        foreach ($file in Get-ChildItem -LiteralPath $full -Recurse -File -Force) {
            $tree[$file.FullName.Substring($full.Length + 1)] = (Get-FileHash -LiteralPath $file.FullName -Algorithm SHA256).Hash
        }
    }
    $tree
}

function Test-SameTree([hashtable]$Expected, [hashtable]$Actual) {
    if ($Expected.Count -ne $Actual.Count) { return $false }
    foreach ($key in $Expected.Keys) { if ($Actual[$key] -ne $Expected[$key]) { return $false } }
    return $true
}

# 能否把一个新建的空目录从 $FromDir 直接改名移到 $ToDir：能，两处就在同一个卷上。连这个空目录都建不出来时（$FromDir
# 不许建子目录），也当作同一个卷：说不准时不拆目录。试完不留下什么。
function Test-OneVolume([string]$FromDir, [string]$ToDir) {
    $name = '.probe-' + [guid]::NewGuid().ToString('N').Substring(0, 8)
    $probe = Join-Path $FromDir $name
    $moved = Join-Path $ToDir ($name + 'm')
    try {
        try { $null = New-Item -ItemType Directory -Path $probe -ErrorAction Stop } catch { return $true }
        [IO.Directory]::Move($probe, $moved)
        $true
    } catch { $false }
    finally {
        foreach ($dir in $probe, $moved) { try { if (Test-Path -LiteralPath $dir) { [IO.Directory]::Delete($dir) } } catch { } }
    }
}

# 移动目录，目标必须还不存在。Move-Item 遇到已存在的目标，会把源目录搬进它里面，多嵌套一层却不报错（两次安装同时进行时
# 可能遇到），[IO.Directory]::Move 则会报错。但后者不能跨卷：skills 是指向另一个盘的 junction 时，它报“拒绝访问”，
# 与目录里有文件被占用（或有终端停在里面）时报的一样。所以失败后先试两处是否在同一个卷上：是，就照原样报错，不把目录
# 拆开；跨卷时先自己建出目标目录（已存在就报错，所以不会搬进别人的目录），再把里面的东西逐个移过去，这样移动可能停在
# 半路。给了 $Started 时，目标一建出（或一次移成）就把它设为 $true：之后出错，目标里的东西都是这次移过去的，由调用方收拾。
function Move-Folder([string]$From, [string]$To, [ref]$Started) {
    try {
        [IO.Directory]::Move($From, $To)
        if ($Started) { $Started.Value = $true }
    } catch [IO.IOException], [UnauthorizedAccessException] {
        $failure = $_
        if ((Test-Path -LiteralPath $To) -or -not (Test-Path -LiteralPath $From -PathType Container)) { throw $failure }
        if (Test-OneVolume ([IO.Path]::GetDirectoryName($From)) ([IO.Path]::GetDirectoryName($To))) { throw $failure }
        $null = New-Item -ItemType Directory -Path $To
        if ($Started) { $Started.Value = $true }
        # -Force：隐藏或只读的子目录，不加它就跨卷移不走（复制了过去，原处却删不掉）。
        foreach ($item in @(Get-ChildItem -LiteralPath $From -Force)) {
            Move-Item -LiteralPath $item.FullName -Destination (Join-Path $To $item.Name) -Force
        }
        # 已经空了；不递归，期间有人放进东西就报错。只读属性会挡住删除，先清掉。
        (Get-Item -LiteralPath $From -Force).Attributes = [IO.FileAttributes]::Directory
        [IO.Directory]::Delete($From)
    }
}

# 把 $From 下的文件逐个移回 $To 里相同的相对位置，$To 已有的不动，移不动的跳过。用于把停在半路的移动倒回去。
function Merge-Folder([string]$From, [string]$To) {
    $root = (Resolve-Path -LiteralPath $From).ProviderPath.TrimEnd('\')
    foreach ($file in @(Get-ChildItem -LiteralPath $root -Recurse -File -Force)) {
        $target = Join-Path $To $file.FullName.Substring($root.Length + 1)
        if (Test-Path -LiteralPath $target) { continue }
        try {
            $null = New-Item -ItemType Directory -Force -Path ([IO.Path]::GetDirectoryName($target))
            Move-Item -LiteralPath $file.FullName -Destination $target
        } catch { }
    }
}

# 查找顺序与 Invoke-Codex.ps1 相同：环境变量 CODEX_EXE（codex.js 或 codex.exe），npm 安装的 codex.cmd 旁边的 codex.js，
# PATH 里的 codex.exe。codex.js 要用 PATH 里的 node.exe 运行，没有 node.exe 时当作没找到。
function Find-Codex {
    $target = $env:CODEX_EXE
    if (-not $target) {
        $shim = Get-Command codex.cmd -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        $js = if ($shim) { Join-Path (Split-Path $shim.Source) 'node_modules\@openai\codex\bin\codex.js' }
        $target = if ($js -and (Test-Path -LiteralPath $js -PathType Leaf)) { $js }
        else { (Get-Command codex.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source }
    }
    if (-not $target -or -not (Test-Path -LiteralPath $target -PathType Leaf)) { return }
    if ($target -notlike '*.js') { return [pscustomobject]@{ File = $target; Prefix = @(); Shown = $target } }
    $node = (Get-Command node.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    if ($node) { [pscustomobject]@{ File = $node; Prefix = @($target); Shown = $target } }
}

# 运行一条 codex 命令并收下全部输出，不显示在屏幕上（login status 的输出含登录方式）。
# 返回 Exit（启动不了或超时为 $null）、Output（标准输出）和给提示用的 Problem（退出码、超时或启动不了的原因）。
# 标准输入立即关闭，命令不会停下来等输入。
function Invoke-CodexQuiet($Codex, [string[]]$Arguments, [int]$TimeoutMs = 30000) {
    $psi = [Diagnostics.ProcessStartInfo]::new($Codex.File)
    foreach ($argument in @($Codex.Prefix) + $Arguments) { $psi.ArgumentList.Add($argument) }
    $psi.RedirectStandardInput = $psi.RedirectStandardOutput = $psi.RedirectStandardError = $true
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.StandardOutputEncoding = $psi.StandardErrorEncoding = [Text.UTF8Encoding]::new($false)
    try { $process = [Diagnostics.Process]::Start($psi) }
    catch { return [pscustomobject]@{ Exit = $null; Output = ''; Problem = "无法启动：$($_.Exception.GetBaseException().Message)" } }
    try {
        $process.StandardInput.Close()
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $null = $process.StandardError.ReadToEndAsync()   # 只为读空，免得 codex 写满管道后卡住
        if (-not $process.WaitForExit($TimeoutMs)) {
            $process.Kill($true)
            return [pscustomobject]@{ Exit = $null; Output = ''; Problem = "$($TimeoutMs / 1000) 秒内没有返回" }
        }
        $process.WaitForExit()
        [pscustomobject]@{ Exit = $process.ExitCode; Output = $stdout.Result.Trim(); Problem = "退出码 $($process.ExitCode)" }
    } finally {
        $process.Dispose()
    }
}

$source = Join-Path $PSScriptRoot 'codex'
if (-not (Test-Path -LiteralPath (Join-Path $source 'SKILL.md') -PathType Leaf)) {
    throw "找不到 $source\SKILL.md。请运行仓库 devai\codex-skill 目录里的 install.ps1。"
}
# 只有空格的路径同样会被解释成当前位置。
if ([string]::IsNullOrWhiteSpace($Destination)) { throw '-Destination 不能只有空格。' }
# 相对路径按 PowerShell 的当前位置解释，不按进程的工作目录。
$Destination = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Destination).TrimEnd('\')
# 旧版要整个移走，备份又放在 skills 的上一级：盘符或共享的根目录都不行。
$skillsDir = [IO.Path]::GetDirectoryName($Destination)
if (-not $skillsDir) { throw "-Destination 不能是根目录: $Destination" }
$backupParent = [IO.Path]::GetDirectoryName($skillsDir)
if (-not $backupParent) { $backupParent = $skillsDir }
$backupRoot = Join-Path $backupParent 'skill-backups'

Write-Host "=== 1. 安装 skill ===" -ForegroundColor Cyan
$wanted = Get-SkillTree $source
$existing = Get-Item -LiteralPath $Destination -Force -ErrorAction SilentlyContinue
if ($existing -and $existing.LinkType) {
    throw "$Destination 是链接（$($existing.LinkType)，指向 $($existing.Target)）。本脚本不改链接：请直接更新它指向的目录，或删掉链接后重跑。"
}
if ($existing -and -not $existing.PSIsContainer) { throw "$Destination 是文件，不是目录。" }
$hasContent = [bool]($existing -and (Get-ChildItem -LiteralPath $Destination -Force | Select-Object -First 1))
# 有内容却没有 SKILL.md，多半不是 skill 目录，而是 -Destination 写错了：不把它整个移走。
if ($hasContent -and -not (Test-Path -LiteralPath (Join-Path $Destination 'SKILL.md') -PathType Leaf)) {
    throw "$Destination 里有内容，但没有 SKILL.md，不像 skill 目录。请检查 -Destination；确实要装在这里，先把这个目录移走。"
}
$oldTree = Get-SkillTree $Destination
if ($existing -and (Test-SameTree $wanted $oldTree)) {
    Write-Host "  [PASS] 已是最新: $Destination ($($wanted.Count) 个文件)"
} else {
    $null = New-Item -ItemType Directory -Force -Path $backupRoot, $skillsDir
    $staging = Join-Path $backupRoot ('.staging-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
    # 名字带随机部分：同时进行的另一次安装用不到同一个备份目录，出错时也就不会把别人的备份当成自己的放回来。
    $backup = Join-Path $backupRoot ('{0}-{1:yyyyMMdd-HHmmss}-{2}' -f [IO.Path]::GetFileName($Destination), (Get-Date), [guid]::NewGuid().ToString('N').Substring(0, 4))
    $oldMoved = $false       # 旧版已有文件移进 $backup
    $oldWhole = $false       # 旧版已整个移进 $backup，$Destination 里不再有它
    $newPlaced = $false      # $Destination 里已有这次放进去的新版文件
    $stagingReady = $false   # $staging 已核对无误
    $swapped = $false
    try {
        Copy-Item -LiteralPath $source -Destination $staging -Recurse
        if (-not (Test-SameTree $wanted (Get-SkillTree $staging))) { throw "复制出的文件与 $source 不一致。" }
        $stagingReady = $true
        if ($hasContent) {
            Move-Folder $Destination $backup ([ref]$oldMoved)
            $oldWhole = $true
        } elseif ($existing) {
            # 空目录，没有要备份的。只读、隐藏属性会挡住删除，先清掉；不递归，期间有人放进东西就报错，不会连它们一起删。
            $existing.Attributes = [IO.FileAttributes]::Directory
            [IO.Directory]::Delete($Destination)
        }
        Move-Folder $staging $Destination ([ref]$newPlaced)
        if (-not (Test-SameTree $wanted (Get-SkillTree $Destination))) { throw "换上后 $Destination 与 $source 不一致。" }
        $swapped = $true
    } finally {
        # 移动做完、还没记下就被 Ctrl+C 打断时，按目录补记：$backup 的名字带随机部分，存在就是这次建的；
        # 核对过的 $staging 不见了，就是已经整个移到了 $Destination。
        if (Test-Path -LiteralPath $backup) { $oldMoved = $true }
        if ($stagingReady -and -not (Test-Path -LiteralPath $staging)) { $newPlaced = $true }
        # 新版没换上去（出错，或按了 Ctrl+C：那时 catch 不会执行，finally 会）：先撤掉放了一半或核对不过的新版，
        # 再把旧版放回原处，放不回就说出它在哪。这里出的错不能打断 finally，也不能盖过原来的错误。
        $newLeft = $newPlaced      # 撤过之后 $Destination 里仍有新版文件
        $restoreBegan = $false     # 放回旧版时已建出 $Destination
        if (-not $swapped) {
            try {
                if ($newPlaced) {
                    Remove-Item -LiteralPath $Destination -Recurse -Force -ErrorAction SilentlyContinue
                    $newLeft = Test-Path -LiteralPath $Destination
                }
                if ($oldMoved) {
                    # 空的 $Destination 里没有可丢的：可能是这次跨卷移新版时刚建出、还没记下就被打断的，可能是撤新版时只删掉了
                    # 里面的文件（目录本身一时删不掉），也可能是期间别处建的空目录。删掉它（不递归，里面有东西就删不掉），好把
                    # 旧版整个放回；删掉了，也就没有没删净的新版。
                    $leftEmpty = (Test-Path -LiteralPath $Destination -PathType Container) -and -not (Get-ChildItem -LiteralPath $Destination -Force | Select-Object -First 1)
                    if ($leftEmpty) { try { (Get-Item -LiteralPath $Destination -Force).Attributes = [IO.FileAttributes]::Directory; [IO.Directory]::Delete($Destination); $newLeft = $false } catch { } }
                    if (-not (Test-Path -LiteralPath $Destination)) { Move-Folder $backup $Destination ([ref]$restoreBegan) }
                    # 旧版跨卷移动时停在了半路，一部分还在原处：把移走的那部分合回去。$Destination 里若是没删净的新版，
                    # 或是旧版整个移走之后别处另建的目录，就不合，免得混在一起，还把完整的备份拆散。
                    elseif (-not $newLeft -and -not $oldWhole) { Merge-Folder $backup $Destination }
                }
            } catch { }
        }
        if (-not $swapped -and $oldMoved) {
            $restored = $false
            try { $restored = Test-SameTree $oldTree (Get-SkillTree $Destination) } catch { }
            if ($restored) {
                # 已原样放回；备份目录里剩下的只是空目录，或者移动中断时留下的副本。
                Remove-Item -LiteralPath $backup -Recurse -Force -ErrorAction SilentlyContinue
            } else {
                $problem = if (-not (Test-Path -LiteralPath $backup)) { "放回后的 $Destination 与原有版本不一致，或者没能读出来核对。" }
                    elseif (-not (Test-Path -LiteralPath $Destination)) { "原有版本没能放回 $Destination，现在在: $backup" }
                    elseif ($newLeft) { "$Destination 里的新版没能删净，原有版本没有放回，现在在: $backup" }
                    elseif ($oldWhole -and -not $restoreBegan) { "安装期间 $Destination 被另外建了出来，没有动它；原有版本没有放回，现在在: $backup" }
                    else { "原有版本没能完整放回 $Destination，没移回去的文件在: $backup" }
                Write-Host "  [FAIL] $problem" -ForegroundColor Red
            }
        }
        if (Test-Path -LiteralPath $staging) { Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue }
        # 首次安装没有旧版要备份，不留下空的备份目录。只删空目录：Remove-Item 遇到期间有人放进东西的目录，会在终端里
        # 问要不要连里面的一起删。
        try { [IO.Directory]::Delete($backupRoot) } catch { }
    }
    if ($oldMoved) { Write-Host "  [INFO] 原有版本已移到: $backup" }
    Write-Host "  [PASS] 已安装: $Destination ($($wanted.Count) 个文件)"
}

Write-Host "=== 2. 检查 Codex CLI ===" -ForegroundColor Cyan
$codex = Find-Codex
if (-not $codex) {
    Write-Host "  [WARN] 没有找到 Codex CLI。请先安装 Node.js，执行 npm install -g @openai/codex，再登录（codex login，或在 ~\.codex\config.toml 里配置模型提供方）。装在别处时，用环境变量 CODEX_EXE 指定 codex.js 或 codex.exe 的完整路径；codex.js 还需要 PATH 里有 node.exe。" -ForegroundColor Yellow
} else {
    $version = Invoke-CodexQuiet $codex '--version'
    if ($version.Exit -ne 0) {
        Write-Host "  [WARN] $($codex.Shown) 无法运行（codex --version：$($version.Problem)）。" -ForegroundColor Yellow
    } else {
        Write-Host "  [PASS] $(($version.Output -split "`r?`n")[0]): $($codex.Shown)"
        $login = Invoke-CodexQuiet $codex 'login', 'status'
        if ($login.Exit -eq 0) {
            Write-Host "  [PASS] 已登录"
        } elseif ($null -eq $login.Exit) {
            Write-Host "  [WARN] 没能确认是否已登录（codex login status：$($login.Problem)），请手动执行确认。" -ForegroundColor Yellow
        } else {
            Write-Host "  [WARN] 尚未登录（codex login status 退出码 $($login.Exit)）：请执行 codex login，或在 ~\.codex\config.toml 里配置模型提供方。" -ForegroundColor Yellow
        }
        # 与 Invoke-Codex.ps1 的默认 -Model、-Effort 相同。模型目录是 Codex 自带的，不代表所配置的提供方一定提供这个模型。
        $models = Invoke-CodexQuiet $codex 'debug', 'models'
        $entry = $null
        $parsed = $false
        if ($models.Exit -eq 0) {
            try {
                $entry = @(($models.Output | ConvertFrom-Json -Depth 50).models) | Where-Object slug -eq 'gpt-6.3-astra' | Select-Object -First 1
                $parsed = $true
            } catch { }
        }
        if (-not $parsed) {
            Write-Host "  [WARN] 没能读出模型目录（codex debug models：$($models.Problem)），请手动执行确认。" -ForegroundColor Yellow
        } elseif (-not $entry) {
            Write-Host "  [WARN] 模型目录里没有 gpt-6.3-astra，调用时请用 -Model 指定其他模型（codex debug models 查看）。" -ForegroundColor Yellow
        } elseif ('ultra' -notin @($entry.supported_reasoning_levels.effort)) {
            Write-Host "  [WARN] 模型目录里的 gpt-6.3-astra 不支持推理等级 ultra，调用时请用 -Effort 指定其他等级。" -ForegroundColor Yellow
        } else {
            Write-Host "  [PASS] 模型目录里有默认模型 gpt-6.3-astra，支持推理等级 ultra"
        }
    }
}

if ($Test) {
    Write-Host "=== 3. 回归测试（假 codex，不耗配额）===" -ForegroundColor Cyan
    $runner = Join-Path $PSScriptRoot 'tests\run-fake-tests.ps1'
    & (Join-Path $PSHOME 'pwsh.exe') -NoProfile -NonInteractive -File $runner -Script (Join-Path $Destination 'scripts\Invoke-Codex.ps1')
    if ($LASTEXITCODE) {
        Write-Host "[FAIL] 回归测试没有全部通过（退出码 $LASTEXITCODE）。" -ForegroundColor Red
        exit 1
    }
}
Write-Host "[OK] 完成。新开的 Claude Code 会话即可使用 codex skill。" -ForegroundColor Green
