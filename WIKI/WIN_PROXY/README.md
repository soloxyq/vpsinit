# Windows PowerShell 窗口级代理

这套方案用于 Windows 11 本机 PowerShell（同时支持 PowerShell 7 与 Windows PowerShell 5.1），按终端窗口按需开关，通过进程级环境变量把流量指向本机代理客户端（默认 Karing 混合端口 `http://127.0.0.1:3066`）。

**它不是 TUN 方案**，不修改 Windows 系统代理、路由表、防火墙或系统时区，也不会影响其他已打开的窗口和桌面程序；新开终端默认关闭（OFF）。需要透明接管不认环境变量的程序或裸 UDP 时，在本机可直接使用 [Windows 单会话透明代理（ProxiFyre）](../WIN_PROXIFYRE/README.md)，或使用 Linux 侧的 [Docker TUN](../DOCKER_TUN/README.md)、[WSL 全局 TUN](../WSL_TUN/README.md)、[VPS 用户级 TUN](../VPS_TUN/README.md)；五套方案差异见 [TUN 方案对比](../TUN方案对比.md)。

## 文件布局与配套脚本

PowerShell 7 与 Windows PowerShell 5.1 各自的 `$PROFILE` 都加载 `xq_common.ps1`。代理开关和 Codex 更新命令共用这份配置，换端口只需改 `$XqProxyPort` 一处。

| 仓库模板 | 本机部署路径 | 编码要求 | 用途 |
| --- | --- | --- | --- |
| [scripts/xq_common.ps1](scripts/xq_common.ps1) | `Documents\PowerShell\xq_common.ps1` | **UTF-8 with BOM** | 共享变量（`$XqProxyHost`、`$XqProxyPort`、`$XqNoProxy`）、4 个代理开关函数和 `xq_codex_update` |
| [scripts/profile.ps7.ps1](scripts/profile.ps7.ps1) | `Documents\PowerShell\Microsoft.PowerShell_profile.ps1` | UTF-8（有/无 BOM 均可） | PowerShell 7 入口，设置 UTF-8 编码，按需初始化 oh-my-posh 和 kiro，加载 `xq_common.ps1` |
| [scripts/profile.ps5.ps1](scripts/profile.ps5.ps1) | `Documents\WindowsPowerShell\Microsoft.PowerShell_profile.ps1` | **UTF-8 with BOM** | Windows PowerShell 5.1 入口：按系统“文档”目录定位并引入 `xq_common.ps1`，加载后清理临时变量 |

> 本机实际使用的 `xq_common.ps1` 另含若干个人本地目录跳转函数，仓库模板已剔除。

## 日常命令

### 1. 纯代理环境变量开关

```powershell
xq_setproxy                     # 使用默认 127.0.0.1:3066
xq_setproxy -proxyPort 7890     # 临时覆盖端口（也支持 -proxyHost、-quiet）
xq_unsetproxy                   # 清除全部代理变量
```

`xq_setproxy` 和 `xq_unsetproxy` 只管理以下 4 个变量。

- `HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY`：`http://<host>:<port>`
- `NO_PROXY`：`127.0.0.1,localhost,::1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12`

### 2. 代理 + 窗口局部时区与语言（Claude Code 等工具环境）

```powershell
xq_proxyon                      # 开启代理 + TZ=PST8PDT + PowerShell 线程语言 en-US
xq_proxyon -proxyPort 7890      # 可临时指定地址/端口
xq_proxyoff                     # 清除代理并原样还原时区与语言
```

行为细节：

- 首次调用 `xq_proxyon` 时，把原本的 `$env:TZ`、`CurrentCulture`、`CurrentUICulture` 保存到 `$global:XqSavedEnv`；重复调用 `xq_proxyon` 时不会覆盖最初保存的值。
- 调用 `xq_proxyoff` 时，调用 `xq_unsetproxy -quiet`，按快照原样还原时区和语言，并移除 `$global:XqSavedEnv`。开启前未定义 `TZ` 时，`$env:TZ = $null` 会彻底删除 `Env:\TZ`（不留空串）。
- 直接执行 `xq_proxyoff` 也会清理上述 4 个代理变量并移除 `Env:\TZ`。

### 3. 检查和更新 Codex CLI 与 daemon

在 Windows PowerShell 5.1 或 PowerShell 7 中都可以运行。先启动 Karing 或指定可用的 HTTP 代理，无需先运行 `npm update -g` 或 `xq_proxyon`。**安装或升级 daemon 时需要 PowerShell 7**。从 5.1 调用时，脚本会查找 `pwsh.exe` 来执行安装器。

```powershell
xq_codex_update -Check           # 联网检查，不安装、不询问重启
xq_codex_update                  # 安装缺少的组件，更新落后的组件
xq_codex_update -proxyPort 7890  # 可临时覆盖代理端口
```

`-Check` 的前两行分别比较 CLI 与 npm 最新版、已安装的 daemon 与官方稳定版。两者都已安装时，第三行比较运行中的 daemon 和本机已安装的 daemon。

| 提示 | 含义与处理 |
| --- | --- |
| 绿色 `[已是最新]`、`[正常运行]` | 对应版本一致。即使当前运行正常，已安装的组件仍可能有更新，需分别看各行。 |
| 黄色 `[可安装]`、`[可更新]` | 去掉 `-Check` 可安装或升级。 |
| 灰色 `[本地较新，发布版 …]` | 保留本地版本，跳过降级。 |
| 黄色 `[待重启]` | 磁盘上的版本较新。去掉 `-Check` 后会询问是否重启，输入 `y` 或 `yes` 才会执行并复查版本。按回车或输入 `N` 可推迟这次重启。 |
| 灰色 `[未运行]` | daemon 明确报告已停止。脚本不会主动启动它。 |
| 黄色 `[高于已安装版本]` | 运行中的 daemon 版本更高，脚本不会请求重启。 |
| 警告 `运行状态未知` | 首次查询失败时查看退出码和错误摘要。仅凭查询失败无法判断 daemon 是否停止。 |

更新时先查两个组件的目标版本，再依次处理 CLI 和 daemon。CLI 通过 `npm.cmd prefix -g` 定位，目标版本取自 `@openai/codex@latest`。CLI 安装或版本校验失败会中止后续操作。其他全局 npm 包保持原样。

- 查询 daemon 稳定版时，若 OpenAI 请求失败、响应格式异常或缺少有效的版本标签（如 `rust-v0.177.4`），脚本会**改查 GitHub Releases**。两处都失败时分别显示原因并停止更新。
- 下载[官方安装脚本](https://releases.openai.com/codex/install.ps1)失败时也会尝试 GitHub Releases。**OpenAI 签名校验失败会直接停止**。安装器只处理 daemon，结束后还原临时环境变量。安装锁被占用时可稍后重试。
- 查询 daemon 状态时，脚本从标准输出解析 JSON，单独处理标准错误。错误摘要先隐藏常见凭据，再限制长度。JSON 无效、状态无法识别或重启后未通过版本校验时会报错。
- 脚本保留[官方稳定版自动更新机制](https://github.com/openai/codex/blob/main/codex-rs/app-server-daemon/README.md#managed-packages)。拒绝本次重启只影响当前命令，后台更新器仍可能在后续检查时重启服务。

## 关键设计依据（含实测结论）

1. **只设大写代理变量，不再重复写小写**：Windows 进程环境块对变量名不区分大小写且保留首次写入的大小写。实测先后写入 `$env:HTTP_PROXY` 与 `$env:http_proxy` 时，环境块内原本就只有大写 `HTTP_PROXY` 一条记录，因此删掉小写赋值后实际环境块完全一致。实测 Windows 原生 `curl.exe` 读取 `http_proxy`/`https_proxy`/`no_proxy` 均可正常命中大写变量。
2. **Node.js 环境代理**。脚本不设置或清除 `NODE_USE_ENV_PROXY`。普通窗口中，Node 原生请求可能忽略 HTTP 代理变量。需要透明转发时可以使用 [Windows 单会话透明代理](../WIN_PROXIFYRE/README.md)。从旧版配置切换时，请在旧窗口执行一次 `Remove-Item Env:\NODE_USE_ENV_PROXY -ErrorAction SilentlyContinue`，再执行 `. $PROFILE`，或从未设置该变量的终端重新打开会话。
3. **时区用 `PST8PDT` 而非 `America/Los_Angeles`**：本机 Windows 11 实测对比：
   - 设为 `America/Los_Angeles` 时，Node 与 Bun 正常识别为 `-08:00`，但原生 Windows Python（UCRT）与 Git 均回退成 UTC（`+00:00`）。
   - 设为 POSIX 写法 `PST8PDT` 时，Node、Bun、Python、Git 全部正确识别为 `-08:00`，且实测 `2026-03-15`（美国 2007 新规与旧规夏令时交界窗口）与 `2026-07-15` 均正确算为夏令时 `-07:00`。
   - 细微差异：Node 将 `Intl.DateTimeFormat().resolvedOptions().timeZone` 归一化为 `America/Los_Angeles`，而 Bun 返回字面量 `PST8PDT`（偏移量均正确）。
4. **共享脚本与 PS 5.1 profile 必须保存为 UTF-8 with BOM**：Windows PowerShell 5.1 读取无 BOM 的 UTF-8 脚本时会按系统 ANSI 代码页（中文 Windows 为 GBK）解码，中文注释和提示字符串会乱码甚至破坏引号配对导致解析失败；UTF-8 with BOM 在 PS 5.1 与 PS 7 中均兼容。
5. **不代理名单**：包含 `127.0.0.1,localhost,::1,192.168.0.0/16,10.0.0.0/8,172.16.0.0/12`，完整覆盖本机回环与 RFC 1918 三段私网。

## Node.js 与 npm 全局配置（`~/.npmrc`）

Windows 开发环境安装大量全局 AI CLI（Codex、Claude Code 等）时，建议在用户目录 `%USERPROFILE%\.npmrc` 维护以下两项配置，同时**不写入**固定代理地址：

```ini
prefix=D:\nodejs-global
allow-scripts=@anthropic-ai/claude-code,@cometix/ccline,@iflow-ai/iflow-cli,@github/keytar,node-pty,better-sqlite3,@qwen-code/audio-capture,@ampcode/cli,@opencode/cli
```

1. **全局包目录与 Node 本体解耦（`prefix`）**：
   - 将 `prefix` 指向独立于 Node.js 安装目录（如 `D:\devtools\nodejs`）之外的专用路径，并将该 `prefix` 目录排在用户 `PATH` 中 Node 本体目录之前。
   - **收益**：原地覆盖升级 Node.js 时，所有已安装的全局 CLI 包以及独立升级的高版本 `npm`（位于 `<prefix>\node_modules\npm`）均完整保留，不会被 Node MSI 安装器重置或混杂。
2. **`npm 12+` 安装脚本白名单（`allow-scripts`）语法与防坑**：
   - `npm 12`（如 `12.2.3`）默认拦截未授权依赖的 `preinstall` / `install` / `postinstall` 脚本；依赖原生编译或平台二进制拉取的包（如 `node-pty`、`better-sqlite3`、`@github/keytar` 及部分 AI CLI）需加入白名单。
   - **必须用英文逗号 `,` 分隔**（或多行 `allow-scripts[]=...`）：按 `@npmcli/config` 的 `parse-allow-scripts-list.js` 实现，列表仅按 `,` 切分后再由 `npm-package-arg` 校验。**切勿用空格分隔**——多项空格拼接会被当成单个非法包名（`EINVALIDPACKAGENAME`）并被整条忽略失效。
   - **版本写法限制**：仅支持裸包名（匹配任意版本）或以 `||` 连接的精确版本号（如 `pkg@1.2.3 || 1.2.4`）；不支持 `^`/`~` 范围或 `@latest` 等 dist-tag（会被警告并忽略）。
   - **作用范围与覆盖风险**：`~/.npmrc` 中的 `allow-scripts` 适用于 `npm install -g`、`npx` / `npm exec`（项目内安装若 `package.json` 声明了 `allowScripts` 对象则会优先使用 `package.json`）。部分第三方 CLI 的自更新器改写 `~/.npmrc` 时可能直接覆盖 `allow-scripts` 导致原有条目丢失，更新后可用 `npm.cmd config get allow-scripts` 核对。
3. **代理与源隔离规范**：
   - **不在 `~/.npmrc` 写死 `proxy` / `https-proxy`**：保证新开普通终端默认直连；需要代理时按窗口执行 `xq_setproxy` / `xq_proxyon`，或在脚本中单次显式传 `--proxy` / `--https-proxy`（如 `xq_codex_update`），或放入 `xq_wintun` 透明代理会话。
   - **全局查询加 `-g`**：执行 `npm.cmd view -g <pkg> version` 查询全局包远端版本，避免当前工作目录项目 `.npmrc` 配置的私有 `registry` 干扰全局查询。

## 新机复现步骤

### 1. 前置检查

- Windows 11 + PowerShell 7（推荐）+ 本地代理客户端（默认 Karing 监听 `127.0.0.1:3066`）。
- 使用 `xq_codex_update` 时，请确认 Node.js 和 npm 可用，并核对全局安装目录。从 Windows PowerShell 5.1 安装或升级 daemon 前，另用 `Get-Command pwsh.exe` 确认能找到 PowerShell 7。

```powershell
node --version
npm.cmd prefix -g
```

### 2. 部署脚本

**升级已有配置时**，先备份两个 `$PROFILE` 和 `xq_common.ps1`，保留自定义代理地址、快捷函数及 `xq_wintun` 加载语句。将新版 `xq_codex_update` 合并到共享脚本，并删除旧 PowerShell 7 入口中同名的函数定义。只更新共享脚本会让旧入口在加载后再次覆盖该函数。

**首次部署时**，在仓库根目录执行以下命令。`Copy-Item` 会覆盖同名文件，已有配置时请按上面的步骤合并。

```powershell
$docs = [Environment]::GetFolderPath("MyDocuments")
New-Item -ItemType Directory -Force -Path "$docs\PowerShell", "$docs\WindowsPowerShell" | Out-Null

Copy-Item "WIKI\WIN_PROXY\scripts\xq_common.ps1"   "$docs\PowerShell\xq_common.ps1"
Copy-Item "WIKI\WIN_PROXY\scripts\profile.ps7.ps1" "$docs\PowerShell\Microsoft.PowerShell_profile.ps1"
Copy-Item "WIKI\WIN_PROXY\scripts\profile.ps5.ps1" "$docs\WindowsPowerShell\Microsoft.PowerShell_profile.ps1"
```

若代理端口不是 `3066`，修改 `Documents\PowerShell\xq_common.ps1` 中的 `$XqProxyPort` 即可（PS 7、PS 5.1 与 `xq_codex_update` 同步生效）。

### 3. 重载与本地自检

在 PowerShell 7 和 Windows PowerShell 5.1 中分别执行：

```powershell
. $PROFILE
xq_proxyon
Get-ChildItem Env: | Where-Object { $_.Name -match 'PROXY|^TZ$' }
Get-Culture
xq_proxyoff
Get-ChildItem Env: | Where-Object { $_.Name -match 'PROXY|^TZ$' }
Get-Culture
```

预期：`xq_proxyon` 后看到 4 个代理变量、`TZ=PST8PDT` 与 `en-US`；`xq_proxyoff` 后上述变量全部清空且文化还原回原系统设置（如 `zh-CN`）。

### 4. 验证 Codex 更新命令

在两个版本的 PowerShell 中分别重载 `$PROFILE` 后执行以下命令。第一条输出应指向 `Documents\PowerShell\xq_common.ps1`。第二条需要可用的代理，检查期间不会安装组件或重启 daemon。

```powershell
(Get-Command xq_codex_update).ScriptBlock.File
xq_codex_update -Check
```

修改模板后，可在仓库根目录运行[离线回归测试](../../tests/test_win_proxy.ps1)。测试模拟发布源、安装和重启，使用临时命令输出验证状态判断。

```powershell
powershell.exe -NoProfile -NonInteractive -File .\tests\test_win_proxy.ps1
pwsh.exe -NoProfile -NonInteractive -File .\tests\test_win_proxy.ps1
```

## 已知限制与边界

- **环境变量代理与 TUN 的边界**：普通窗口仍只会影响主动读取 `HTTP_PROXY` 等变量的程序。透明代理会话由 ProxiFyre 在包层接管，不依赖 `NODE_USE_ENV_PROXY`。
- **UDP 与 ICMP**：HTTP/HTTPS 环境变量代理不处理普通 UDP 和 ICMP；仅显式支持 `ALL_PROXY` 或 SOCKS5 的少数工具例外。
- **DNS 与 IPv6**：不在系统层接管 DNS，也不阻断 IPv6。经 HTTP 代理发起的域名请求一般由代理端解析，但直连程序或自行先做本地解析的程序仍走 Windows 系统 DNS。
- **进程作用域与嵌套窗口**：仅作用于当前 PowerShell 窗口及其之后启动的子进程。若在一个已经开启 `xq_proxyon` 的父窗口内再启动子 `pwsh`，子窗口会继承父窗口的 `TZ` 和代理变量；在子窗口直接运行 `xq_proxyoff` 会清除它们，但若在子窗口先运行 `xq_proxyon` 再 `xq_proxyoff`，`TZ` 会还原成子窗口启动时继承的值。
- **语言设置不传给子进程**：`[Thread]::CurrentThread.CurrentCulture` / `CurrentUICulture` 只影响当前 PowerShell 窗口自身输出，不影响 Claude Code、Node、Python 等子进程。
- **POSIX 区分大小写子环境**：若从开启代理的 PowerShell 窗口启动 Git Bash / MSYS2 等区分大小写的 POSIX 环境，环境块中的变量名为大写（`HTTP_PROXY` 等），只检查小写 `$http_proxy` 的 POSIX 脚本可能无法读取。
- **CIDR 兼容性与全代理端口边界**：`NO_PROXY` 中的三个私网 CIDR（`192.168.0.0/16`、`10.0.0.0/8`、`172.16.0.0/12`）并非所有常见客户端都识别。本机实测原生 `curl.exe` (`8.21.0`) 支持 CIDR 直连绕过；但 `npm` (`12.2.3`)、Node.js (`v22.24.0` 内置 `undici`) 与 Python 标准库 `urllib` 均不识别 CIDR。由于本机默认配置的 `3066` 为 Karing **全代理端口**（不做私网/国内分流，规则分流端口为 `16789`），上述不识别 CIDR 的客户端在开启环境变量代理后访问局域网私网 IP 时会被直接发往远端代理节点而连接失败——需将具体私网 IP/主机后缀写入 `NO_PROXY`、临时执行 `xq_unsetproxy`，或按需切换至规则分流端口 `16789`。

## 本机验证记录

### 2026-12-14 · Codex 更新命令

在 Windows PowerShell `5.1.26100.9818` 和 PowerShell `7.6.11` 中直接加载仓库共享脚本，分别执行 `xq_codex_update -Check`。CLI、npm 最新版、已安装的 daemon、官方稳定版和运行版本均为 `0.177.4`。两个入口和共享脚本均通过语法及 BOM 检查，代理重复开启和关闭后的语言还原也通过了检查。

两个版本均通过离线回归测试，覆盖发布源回退、按组件更新、跳过降级、重启确认、版本校验、标准错误与 JSON 分离及跨行凭据脱敏。安装和重启使用模拟命令，本次没有执行真实升级或重启。

### 2026-12-12 · 窗口代理与初版更新命令

验证环境：Windows 11、PowerShell `7.7.0`、Windows PowerShell `5.1.26100.9168`、Node.js `v22.24.0`（当日由 `v22.17.0` 原地升级至 `D:\devtools\nodejs\`；全局 npm 包前缀由 `~/.npmrc` 指向独立目录，升级后全部保留）。

已在本机实测通过：

- **编码与语法**：`xq_common.ps1` 与 PS 5.1 profile 均为 `UTF-8 with BOM`；两个 profile 与共享脚本 AST 解析 0 语法错误，PS 5.1 下中文提示无乱码。
- **双环境开关与还原**。在 PS 7.7.0 与 PS 5.1 下分别测试了 `. $PROFILE`、代理开关和重复调用。关闭后语言恢复为 `zh-CN`，临时时区、代理变量与 `$global:XqSavedEnv` 均已清理。PS 5.1 加载后没有临时变量 `$xqCommon` 残留。
- **大小写与 curl**：验证 Windows 环境块同键不区分大小写且保留首次大小写；仅设大写变量时，原生 `C:\Windows\System32\curl.exe` (`8.21.0`) 实测命中 `http_proxy`、`https_proxy`、`no_proxy`。
- **时区与夏令时边界**：对比 `TZ=America/Los_Angeles` 与 `TZ=PST8PDT`；前者导致本机 Python 和 Git 回退 `+00:00`，后者使 Node、Bun、Python、Git 在当前冬季（`-08:00`）及 `2026-03-15`、`2026-07-15`（`-07:00`）均准确解析。
- **Codex 更新**：本机 PowerShell 7 已验证代理查询、安装脚本签名、CLI 与 daemon 版本读取。使用临时目录和模拟命令测试了独立升级、跳过安装、重启确认和失败中止等分支。

未覆盖项（未在本次验证中实测）：

- 真实公网代理节点故障时的客户端行为。
- 从 PowerShell 拉起 Git Bash / MSYS2 等区分大小写 POSIX 子环境后的代理变量读取。
- `xq_codex_update` 在新版本发布时的真实安装和运行中 daemon 重启。

时区、语言和代理设置不会改变实际所在地，也不保证第三方账号的地区资格或风控结果。服务使用地区应以提供方的规则和真实使用情况为准。
