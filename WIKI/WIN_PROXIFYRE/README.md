# Windows 11 原生单会话透明代理（ProxiFyre + ETW 进程树）

记录日期：2026-12-12（2026-12-16 扩展多路可调端口路由）。这套方案在 Windows 11 原生环境（不经 WSL、不建 Wintun 虚拟网卡、不改系统路由表）下，用开源的 `ProxiFyre 2.10.0` + `Windows Packet Filter (WinpkFilter 3.6.2.1)` NDIS 轻量化过滤驱动，结合本地编译的驻留启动壳 `xq-tun-run.exe`（及按端口隔离的槽位启动壳 `routes\xq-tun-run-<port>.exe`）与 ETW 子进程树追踪（`includeChildren: true`），把**单个代理终端会话（或单次 `xq_wintun run` 命令）及其派生的全部子孙进程**的 IPv4 **TCP 与 UDP（含 QUIC）** 流量透明转发给指定本地 SOCKS5 端口（默认 `127.0.0.1:3066`，或按 `-Route` / `-Port` 指定多路 Mihomo 7 国槽位 `17001..17007` / `v2rayN` `16880`），同时直接阻断匹配进程的公网 IPv6 以防本机双栈泄漏。

默认规则不接管普通终端窗口、微信、国内软件和游戏。这些程序仍按各自的网络配置连接。`ProxiFyreService` 启动模式保持 `Manual`，Windows 重启后默认关闭（OFF）。与其他方案的取舍见 [代理与 TUN 方案对比](../TUN方案对比.md)。若只需要零驱动的轻量环境变量代理，看 [WIN_PROXY](../WIN_PROXY/README.md)。

## 工作原理

```text
普通窗口 / 微信 / 游戏 ──(不命中规则)──────────────────────────▶ 沿用各自的网络配置
xq_wintun shell / run  ──▶ xq-tun-run.exe (默认) 或 routes\xq-tun-run-<port>.exe (多路槽位)
                             └─▶ pwsh / cmd / node / python / curl / 任意子孙进程 (ETW 最多 256 层追踪)
                                   ├─ 私网 / 链路本地 / 多播 (bypassLan: true) ──▶ 原生直连
                                   ├─ 公网 IPv4 TCP + UDP ──▶ ProxiFyre 本地监听器 ──▶ 目标 SOCKS5 端口 (默认 3066 / 槽位 17001..17007 / v2rayN 16880)
                                   └─ 公网 IPv6 ──▶ 被 ProxiFyre 直接阻断（防本机公网 IPv6 泄漏，促使程序回落 IPv4）
```

关键设计点：

1. **为什么不用 Wintun（`sing-box` TUN）做宿主机局部代理**：Windows 宿主只有单张共享路由表，挂上 Wintun 默认路由后，微信和游戏的每个数据包也必须先进用户态 Wintun 查进程表再直出，增加延迟和回环风险，且核心异常退出会拖累全机断网。NDIS 过滤层不改路由表、不建虚拟网卡。
2. **为什么需要独立驻留壳 `xq-tun-run.exe`**：
   - 直接对 `pwsh.exe` 设置 `includeChildren: true` 会把全机所有 PowerShell 窗口全部代理（并触发官方 `INCLUDE_CHILDREN_BROAD_ROOT` 警告）。
   - 按 ProxiFyre 2.10.0 规范，秒退的启动器在进程启动最初几秒或服务重启时会丢失父子继承链。`xq-tun-run.exe`（由系统内置 `csc.exe` 从明文 [`scripts/xq-tun-run.cs`](scripts/xq-tun-run.cs) 本地编译）全程 `WaitForExit()` 驻留到子进程结束，并忽略父进程自身的 `Ctrl+C` 终止，确保整棵进程树稳定继承。
3. **启动前检查**。`on`、`shell`、`run`、`start` 均检查 `app-config.json` 和其中指定的 SOCKS5 上游。认证与 `UDP ASSOCIATE` 共用一次握手超时，支持分段回包。握手通过只说明代理接受了请求，公网可用性需另行验证。若服务已在运行且磁盘 `app-config.json` 修改时间晚于服务进程启动时间（配置待重载），`shell`、`run`、`start` 会拒绝启动并提示先重载服务，防止会话按旧规则或错误出口运行（`on` 给出黄色提醒，`status` 标 `[WARN]`）。等待托盘启动后，四个入口再次确认 `ProxiFyreService` 处于 `Running`，服务停止时取消启动。托盘本身缺失或启动失败不阻止正常会话。
4. **防本机公网 IPv6 泄漏**：规则限定 `"supportedAddressFamilies": ["IPv4"]`。根据 ProxiFyre 2.10.0 机制，匹配进程发往不支持地址族（IPv6）的流量会被直接丢弃（日志记录 `Blocking IPv6 TCP traffic`），绝不回退直连，应用程序随即回落到 IPv4 经代理出站。
5. Windows 的常规域名查询由系统共享的 `Dnscache` 服务发出，默认使用 `"dns": { "mode": "Direct" }`。`xq_wintun shell`、`run`、`start` 默认继承当前窗口的代理变量和 `TZ`。托盘由桌面 `explorer.exe` 启动，托盘菜单打开的终端使用桌面登录环境，不带启动托盘的那个窗口里临时设置的变量（explorer 启动失败、改由终端启动时例外，见“托盘不随终端退出”）。`-NoEnv` 可在启动时清除继承的 `HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY`、`NO_PROXY` 和 `TZ`。如需指定子窗口的时区和语言，可用 `xq_wintun shell -US` 或 `xq_wintun shell -SG`。

## 配套脚本清单

| 文件 | 用途 |
| --- | --- |
| [scripts/xq-tun-run.cs](scripts/xq-tun-run.cs) | 驻留启动壳明文 C# 源码；安装时由 Windows 内置 `.NET Framework csc.exe` 编译到 `%LOCALAPPDATA%\xq-wintun\xq-tun-run.exe`，注入 `XQ_WINTUN_ACTIVE=1` 与 `XQ_WINTUN_ROOT_PID`。必须指定要启动的程序，不带参数时直接报错退出（退出码 `2`），不再自动打开默认 shell |
| [scripts/xq-tun-tray.cs](scripts/xq-tun-tray.cs) | 右下角状态托盘与现代化配置窗口（跟随 Win11 系统深浅色与高 DPI），提供「概览与上游」「代理程序」「排除列表」「高级 JSON」「多路路由」「活跃会话」六页导航（`Ctrl+1~6`），支持公网出口 IP 与国家探测、进程/文件/文件夹选择与拖放、经 Clash Verge Named Pipe / HTTP API 免 UAC 热切换槽位节点与测速、托盘右键多路快捷入口、配置待重载检测、窗口内启停重载服务，以及子进程跟踪中断和服务意外停摆的告警 |
| [scripts/install.ps1](scripts/install.ps1) | `-Check` 只读预检（占用检查同时覆盖 `routes\xq-tun-run-*.exe`）。正式运行下载并核对两份固定版本 MSI 的字节长度、SHA-256 及 WinpkFilter 签名，先在临时暂存目录完成编译，再校验并执行 [install-admin.ps1](scripts/install-admin.ps1) 的内存快照（提权上下文内将 MSI 复制到 `$env:ProgramFiles` 管理员独占暂存目录并二次复验长度/SHA-256/数字签名后才交给 `msiexec`）。提权安装成功后依次替换启动壳、槽位副本、托盘与 `xq_wintun.ps1`。替换出错即停止，已替换的文件不回滚，重跑即可完成更新。编译失败、取消 UAC 或提权安装失败时不替换这些文件，已完成的 MSI 安装不会撤销。重装默认保留配置 |
| [scripts/xq_wintun.ps1](scripts/xq_wintun.ps1) | 日常控制函数 `xq_wintun`（PowerShell 7.3+，内置动态 `Tab` 参数自动补全），支持 `on` / `off`（仅开关 `ProxiFyreService` 与托盘，不强关常驻 Clash Verge）、`status [-Verify]`（含配置未重载检测、多路路由摘要与普通权限端到端公网出口比对自检）、`ui`、`route [list\|nodes\|set\|ping\|verify\|alias\|default\|refresh\|sync-pf]`（提权同步改用 `-EncodedCommand` 零 `.ps1` 落盘 `%TEMP%` 并锚定双 SHA-256 哈希）、`shell [-Route <别名> \| -Port <端口>] [-US/-SG/-JP/-HK/-DE/-UK/-KR/-NoRegion] [-NoEnv]`、`run`、`start`、`diag [-NoNetwork]`、`update [<仓库根目录或 scripts 目录>] [-Check]` |
| [mihomo/mihomo-profile.template.yaml](mihomo/mihomo-profile.template.yaml) | Clash Verge Rev（Mihomo Meta 内核）多端口路由脱敏配置模板：默认 `log-level: warning`、`lan-allowed-ips` 仅限制 TCP 来源、`rules` 首条拦截非回环来源直接访问回环地址、内置 `proxy-providers` 订阅拉取（`proxy: DIRECT` 防冷启动自锁与 `support-x25519mlkem768` 后量子兼容）、策略组（规则分流用的 `default` 与 `美国出口`..`韩国出口`，所有组首位固定 `REJECT` 防静默回落直连）及 `0.0.0.0:17001..17007`（本机与局域网/WSL 均可访问）混合监听端口，并预留接管 `3066`（仅本机全局）/`4066`（局域网全局）的注释配置段，这两个端口与 `17001` 同走 `美国出口` |
| [scripts/verify.ps1](scripts/verify.ps1) | 6 项真机对照验收脚本：强制拦截运行在主启动壳或任意槽位启动壳（`xq-tun-run-*.exe`）进程树内的误跑；过滤 WSL/Hyper-V 虚拟网卡选物理默认网关；强制校验单行合法 IPv4 响应防异常假阳性；只读对比普通进程与 `-NoEnv` 代理会话的裸 TCP、裸 UDP STUN、公网 IPv6 阻断、`bypassLan` 及三级子进程树继承；公网 IP 自动脱敏显示 |
| [scripts/uninstall.ps1](scripts/uninstall.ps1) | 通过 `-EncodedCommand` 提权，不在 `%TEMP%` 写入脚本。结束托盘和启动壳、停止服务、卸载 `ProxiFyre` MSI 并清理本地编译产物。**默认保留 `$env:ProgramFiles\ProxiFyre` 下的配置、备份、日志、`%LOCALAPPDATA%\xq-wintun\routes.json` 与 `%LOCALAPPDATA%\ProxiFyreUI` 下的个人设置**（加 `-PurgeConfig` 才一并清除）。加 `-RemoveDriver` 一并卸载 `Windows Packet Filter`，加 `-RestoreProxifier` 恢复启动 `ProxifierDrv`。若找不到有效的 MSI 卸载项，但对应的服务或 `ProxiFyre.exe` 仍在，则视为卸载失败。提权阶段出错即停止，报告失败和跳过的步骤 |
| [scripts/setup-elevation.ps1](scripts/setup-elevation.ps1) | 安装与卸载共用的提权辅助脚本，需与两者放在同一目录。通过一次性本机命名管道回传错误，管道允许调用者和本机管理员访问，托盘和 `route sync-pf` 使用退出码 |

`install.ps1` 在 UAC 前记录 `install-admin.ps1` 的 SHA-256，获批后对读入的字节重新校验，通过后在内存中执行。校验只能发现两次读取之间的变化。安装前请确认仓库内容可信，限制自动化工具对安装源、`%LOCALAPPDATA%\xq-wintun` 和 PowerShell 配置的写权限。

升级时，在 `install.ps1` 中更新安装包文件名、下载地址、字节长度和 SHA-256，在 `install-admin.ps1` 中同步更新版本号、字节长度和 SHA-256。版本号须与新包中 `ndisrd.sys` 或 `ProxiFyre.exe` 的文件版本一致。重跑 `install.ps1` 时，已装组件的文件版本低于该版本号才会运行对应的 MSI。

- `Windows.Packet.Filter.3.6.2.1.x64.msi`：`819200` 字节，SHA-256 `9c388c0b7f189f7fa98720bae2caecf7d64f30910838b80b438ecf8956b8502c`（校验有效 Authenticode 签名）
- `ProxiFyre-2.10.0-win-x64.msi`：`1937408` 字节，SHA-256 `8e161a37c492cdaf6ccdacc41f7fe1f818a3e3037f65c39d1842a792cd6e7a31`

## 首次部署步骤

要在另一台电脑上沿用本机的配置和托盘，请用[一键安装包](../../tools/win-setup/README.md)。

请使用 Windows 11 x64、**PowerShell 7.3 或更高版本**、`.NET Framework >= 4.7.2`、Visual C++ 2015–2022 x64 运行库 `>= 14.44.35211.0`，并确认本机上游代理客户端（推荐 **Clash Verge Rev / Mihomo Meta**，亦兼容 Karing 或任意支持 SOCKS5 TCP + `UDP ASSOCIATE` 的代理）已监听 `127.0.0.1:3066`。以下命令均在仓库根目录执行。

1. **只读预检**（不下载、不改系统）：

```powershell
pwsh -NoProfile -File .\WIKI\WIN_PROXIFYRE\scripts\install.ps1 -Check
```

2. **正式安装**：

```powershell
# 默认安装后保持服务 OFF；加 -StartService 可在同一次 UAC 提权内一并启动服务
# 若机器上装有 Proxifier，建议加 -StopProxifier 先停止 Proxifier.exe 与 ProxifierDrv 排除双驱动叠加
pwsh -NoProfile -File .\WIKI\WIN_PROXIFYRE\scripts\install.ps1 -StopProxifier -StartService
```

3. **运行 6 项真机对照验收**（在未进入 `[TUN]` 的普通直连窗口执行；退出码：`0` = `[ALL PASS]` 全部通过，`2` = `[PARTIAL]` 无失败但含未核实项如宿主无公网 IPv6，`1` = `[FAILED]` 存在失败）：

```powershell
pwsh -NoProfile -File .\WIKI\WIN_PROXIFYRE\scripts\verify.ps1
```

4. **确认控制脚本并（可选）接入日常 PowerShell `$PROFILE`**：

正式安装会把两个 exe 编译到 `%LOCALAPPDATA%\xq-wintun`，并把仓库中的 `xq_wintun.ps1` 复制到同一目录。托盘右键的终端菜单依赖这份脚本，不是可选项。目标位置已有内容不同的脚本时，安装器会先备份为 `xq_wintun.ps1.bak` 再覆盖。

接入 `$PROFILE` 是可选步骤，作用是让日常窗口也能直接使用 `xq_wintun` 命令。在 `$PROFILE` 或由它加载的 `Documents\PowerShell\xq_common.ps1` 末尾加入下列代码，放在 oh-my-posh 初始化之后。已有加载语句时只保留一处。

```powershell
if (Test-Path -LiteralPath "$env:LOCALAPPDATA\xq-wintun\xq_wintun.ps1" -PathType Leaf) {
    . "$env:LOCALAPPDATA\xq-wintun\xq_wintun.ps1"
}
```

脚本只在窗口启动时加载一次，重新部署后，已打开的窗口仍在用旧版本。新开窗口或执行 `. $PROFILE` 后，用 `(Get-Command xq_wintun).ScriptBlock.File` 核对实际加载的文件。若原配置直接加载仓库中的脚本，更新仓库后重载即可。

## 重装与重置

- 直接重跑 `install.ps1` 默认保留已有 `app-config.json` 和 `.bak`，沿用配置中的上游进行预检和下载。已经运行的服务无需为脚本更新而重启。配置中的目标路径仍须匹配当前用户。
- 安装器每次都会重新编译启动壳。先退出所有 `[TUN]` 终端及经 `xq_wintun run`、`start` 启动的程序（包括以管理员身份打开的），否则预检会停止。
- 现有配置损坏、规则无效或路径不匹配时，安装器在下载和关闭托盘前停止。预检后配置发生变化时请重新执行安装。
- 升级 ProxiFyre 时，MSI 覆盖或删除了已有配置，或者安装失败，都会写回原配置；安装失败或中断时若原运行中的服务已被停掉，也会尝试恢复启动。MSI 开始后不会因 Ctrl+C 停止：在管理员窗口中按 Ctrl+C，安装器会等 MSI 结束、完成恢复后才停下；在普通窗口中按 Ctrl+C，只是安装器提前返回，隐藏的提权窗口仍会把安装做完（已实测）。安装和卸载的提权阶段共用全局安装锁和配置锁。卸载器拿到两把锁后才会结束托盘和启动壳。安装器在预检和关闭托盘前检查这两把锁，遇到占用会在弹出 UAC 前停下。安装或卸载提权后若拿不到任一把锁，会在改动配置和服务前退出。
- **只有明确需要重建规则时才加 `-ResetConfig`**。这会将原文件备份到同目录的 `app-config.json.bak`，替换上一次备份，再按默认规则重建。已有配置时，指定 `-ProxyHost` 或 `-ProxyPort` 也必须加 `-ResetConfig`。仅修改出口可用托盘设置。
- 重置时运行中的服务重载一次，已停止的服务仅在指定 `-StartService` 时启动。重载失败请检查服务状态和备份，新文件可能已写入，安装器不会自动回滚。

```powershell
# 预览重置，仍然只读
pwsh -NoProfile -File .\WIKI\WIN_PROXIFYRE\scripts\install.ps1 -Check -ResetConfig -ProxyPort 3066
```

## 日常使用、右下角托盘 UI 与 IDE 整体接入

```powershell
xq_wintun on                            # 仅开启后台 ProxiFyreService 与右下角托盘（不自动进入子会话）
xq_wintun shell                         # 在当前窗口进入 [TUN] 透明代理子会话，继承父窗口环境变量
xq_wintun shell -US                     # 进入 [TUN:US] 会话：洛杉矶时区，英文（美国）
xq_wintun shell -SG                     # 进入 [TUN:SG] 会话：新加坡时区，中文（新加坡）
exit                                    # 结束当前 [TUN] 子会话并返回原窗口，后台服务状态不变
xq_wintun off                           # 仅停止后台 ProxiFyreService（不自动关闭当前窗口）
xq_wintun status                        # 免提权查看驱动、服务、托盘、子进程跟踪、配置、上游握手及当前窗口归属
xq_wintun status -Verify                # 比对本次 IP 出口。会话内测当前窗口的新子进程，普通窗口测新启动壳
xq_wintun route verify                  # 免提权比对主出口和各槽位的透明出口，并核对槽位出口国家
xq_wintun diag                          # 写入脱敏诊断报告（含端到端检查）
xq_wintun diag -NoNetwork               # 跳过端到端公网检查
xq_wintun update <仓库根目录>            # 从代码检出目录编译并部署脚本、托盘和启动壳
xq_wintun update -Check                  # 只显示更新计划，不修改文件
xq_wintun ui                            # 直接打开“代理出口 + app-config.json 配置与热重载”界面（双击托盘图标同效）
xq_wintun run opencode --version        # 通过 PATH 解析 npm 安装的 opencode.cmd
xq_wintun run opencode                  # 在当前窗口启动 OpenCode
xq_wintun run curl.exe -I https://example.com/
xq_wintun start "D:\...\Code.exe"       # 后台启动。仅确认启动壳已创建，目标程序可能随后退出
```
`run` 和 `start` 先按 PowerShell 的应用程序搜索规则解析绝对路径。运行当前目录的程序请显式使用 `.\程序.exe`。
运行 npm 命令时直接传命令名即可。对于 `.cmd` 和 `.bat`，`run`、`start` 都按独立参数传给批处理入口。在 PowerShell 中用单引号包住含特殊字符的参数，例如 `'https://example.com/?a=1&b=2'`。含内嵌双引号、换行或空字符的批处理参数会被拒绝，此时请直接调用目标 `.exe`。显式调用 `cmd.exe /c` 时，命令解释器仍按自己的语法解析命令。

加载 `xq_wintun.ps1` 后自动注册 **PowerShell `Tab` 参数补全**：输入 `xq_wintun ` 按 `Tab` 可补全全部子命令（含 `route`、`diag`、`update`）；`status` 后可补全 `-Verify`；`diag` 后可补全 `-NoNetwork`；`update` 后可补全 `-Check`，源目录参数保留 PowerShell 原生文件路径补全。`route` 后可补全 `list`/`nodes`/`set`/`ping`/`verify`/`alias`/`default`/`refresh`/`sync-pf`。`set`、`alias`、`ping` 和 `default` 后可补全 `routes.json` 中的别名，`ping` 还可补全 `all`，`default` 还可补全 `none`。`route alias <旧别名> <新别名>` 后可补全 `-Region` 及其取值（7 个地区和 `none`）。`route verify` 后可补全 `main`、路由别名、端口和 `-Json`。`shell`、`run` 和 `start` 也支持在 `-Port` 后补全端口。`shell` 后可补全 `-Route`、`-Port`、`-US`/`-SG`/`-JP`/`-HK`/`-DE`/`-UK`/`-KR`/`-NoRegion`（自动过滤互斥项）与 `-NoEnv`；`run` 和 `start` 在输入 `-` 前缀时补全 `-Route`、`-Port`、`-NoEnv` 与 `--`，在空词或路径前缀（如 `.\`）下保留 PowerShell 原生文件路径补全。

### 脱敏诊断报告

`xq_wintun diag` 只读收集系统、服务、ProxiFyre 配置、路由、监听端口、SOCKS5 握手、Mihomo 状态、端到端自检、活动会话、托盘和最新安装日志，写入 `%LOCALAPPDATA%\xq-wintun\diag`，保留最近十份，可直接贴到 issue 或聊天中。某一节出错时只在该节记下错误，其余各节照常输出。命令不启动托盘、不写配置、不提权；`-NoNetwork` 跳过端到端公网检查。报告中的 IPv4/IPv6 地址、用户名、计算机名、用户目录、控制器密钥、管道名、令牌、Bearer/Basic 凭据和外部 URL 都会脱敏，节点名换成哈希；回环地址、策略组名和版本号保留。

### 从代码检出目录更新

`xq_wintun update <仓库根目录>`（也可传 `WIKI\WIN_PROXIFYRE\scripts`）只部署控制脚本、托盘和启动壳，不安装或升级驱动、ProxiFyre、服务或配置。命令先编译需要重建的组件，再依次替换启动壳（连同 `routes` 下的槽位副本）、脚本和托盘，并在 `%LOCALAPPDATA%\xq-wintun\build-info.json` 记录源目录和哈希，之后省略源目录时沿用上次的源目录。安装脚本也会写这份记录，从安装包安装时保留原来的源目录。比较脚本和源码时忽略换行符差异，各台电脑的 Git 换行设置不同也不会误报。`-Check` 只显示计划，不编译、不改文件。

- 还有 [TUN] 窗口或由 `xq_wintun run` / `start` 启动的程序在运行时，启动壳被占用，本次跳过启动壳，脚本和托盘照常更新。
- 托盘打开着配置窗口或对话框时跳过托盘。否则，部署目录里正在运行的托盘会先被结束，换上新文件后重新启动；新托盘 10 秒内没有启动就换回旧文件。托盘被跳过而旧托盘不支持新脚本时，脚本也保留旧版。
- 替换脚本前先做语法检查；旧脚本备份为 `xq_wintun.ps1.<时间>.bak`，保留最近五份。
- 安装、卸载或配置写入进行中，或另一个 `update` 正在运行时，命令直接拒绝。

部署目录中的旧脚本还没有 `update` 命令时，先在普通窗口中用 `. <仓库根目录>\WIKI\WIN_PROXIFYRE\scripts\xq_wintun.ps1` 载入新脚本，再运行 `xq_wintun update <仓库根目录>`。脚本替换后，当前窗口仍使用旧函数，请执行 `. $PROFILE` 或打开新窗口。

手工或外部工具直接修改 `C:\Program Files\ProxiFyre\app-config.json` 而未重启 `ProxiFyreService` 时，控制脚本与托盘均会通过免提权比对配置文件修改时间与 Session 0 服务进程启动时间（500 ms 容差）识别出**配置待重载**状态：`xq_wintun status` 输出黄色 `[WARN]`，`xq_wintun shell` / `run` / `start` 拒绝启动新会话，托盘右键打开终端时则会弹窗支持一键重载服务后再打开终端。

启动壳和托盘分别由 `xq-tun-run.cs` 和 `xq-tun-tray.cs` 编译。新版托盘在打开终端和执行端到端自检前都会检查控制脚本的 `# xq_wintun-tray-api: 5` 标记。缺少标记时会拒绝执行并提示更新。新版脚本同时保留 `# xq_wintun-tray-api: 4`，已部署的旧托盘仍可用它打开终端。推荐用 `xq_wintun update` 更新，它会按这些标记检查托盘与脚本是否兼容。手工更新托盘时，请把 `xq_wintun.ps1` 一并复制到 `%LOCALAPPDATA%\xq-wintun`；只更新控制函数时，复制脚本并重载 `$PROFILE` 即可。

```powershell
Copy-Item -LiteralPath .\WIKI\WIN_PROXIFYRE\scripts\xq_wintun.ps1 -Destination "$env:LOCALAPPDATA\xq-wintun\xq_wintun.ps1"
```

### 为 PowerShell 7 子窗口指定时区和语言（7 国预设）

从普通 PowerShell 7 窗口执行 `xq_wintun shell -US` / `-SG` / `-JP` / `-HK` / `-DE` / `-UK` / `-KR`（服务尚未启动时先执行 `xq_wintun on`），或直接用 `xq_wintun shell -Route <国家别名>`（7 个默认国家槽位已自带对应默认地区，临时屏蔽可加 `-NoRegion`）。7 个地区参数和 `-NoRegion` 最多只能选一个，混用会报错。已在 `[TUN]` 窗口时，先输入 `exit` 返回原窗口再切换。地区只决定时区和语言，出口 IP 所在国家由所选端口对应节点决定。

| 参数 | 时区 (`TZ`) | PowerShell 语言与区域 | `LANG`、`LC_ALL`、`LC_CTYPE` | 提示符标签 |
| --- | --- | --- | --- | --- |
| `-US` | 洛杉矶，冬季 UTC−8、夏季 UTC−7（`PST8PDT`） | `en-US` | `en_US.UTF-8` | `[TUN:US]` |
| `-SG` | 新加坡，全年 UTC+8（本机已为新加坡时区时清 `TZ`，否则 `Asia/Singapore`） | `zh-SG` | `zh_SG.UTF-8` | `[TUN:SG]` |
| `-JP` | 东京，全年 UTC+9（`Asia/Tokyo`） | `en-US`（仅切时区，终端保持英文） | `en_US.UTF-8` | `[TUN:JP]` |
| `-HK` | 香港，全年 UTC+8（`Asia/Hong_Kong`） | `zh-HK` | `zh_HK.UTF-8` | `[TUN:HK]` |
| `-DE` | 柏林，冬季 UTC+1、夏季 UTC+2（`Europe/Berlin`） | `en-US`（仅切时区，终端保持英文） | `en_US.UTF-8` | `[TUN:DE]` |
| `-UK` | 伦敦，冬季 UTC+0、夏季 UTC+1（`Europe/London`） | `en-GB` | `en_GB.UTF-8` | `[TUN:UK]` |
| `-KR` | 首尔，全年 UTC+9（`Asia/Seoul`） | `en-US`（仅切时区，终端保持英文） | `en_US.UTF-8` | `[TUN:KR]` |

进入会话时会显示所选地区的当前时间和偏移。地区选项只影响这次会话，不修改 Windows 系统设置。`xq_wintun shell -NoEnv -JP` 会清除继承的代理变量并按所选地区设置 `TZ`。子会话结束或启动失败时，父窗口恢复本次临时修改的环境变量。

子进程启动前会收到地区环境变量。首个交互式子窗口在加载 `$PROFILE` 后设置 `Culture` 和 `UICulture`。后续启动的 `pwsh` 只有在加载 `xq_wintun.ps1` 时才会按 `XQ_WINTUN_REGION` 应用相应的 PowerShell 语言设置。`pwsh -NoProfile` 仍会继承环境变量，线程语言可能使用系统默认值。需要同步时可在该进程内显式加载控制脚本。

- `-US`（`PST8PDT`）在 Node.js、Windows 本机 Python 和 Git 下均准确。`-UK`（`Europe/London`）在 Node.js 下准确，但 Windows 本机 Python 和 Git 按美国日期切换夏令时，英美不同步的日子会快 1 小时，每年约 3 至 4 周：2026 年为 3 月 8–28 日和 10 月 25–31 日，2027 年为 3 月 14–27 日和 10 月 31 日至 11 月 6 日（以上按 2026、2027 年逐日实测）。`-JP`/`-HK`/`-DE`/`-KR` 及非新加坡系统上的 `-SG` 采用标准 IANA 写法，Node.js / Electron / Go 等现代运行时精准识别城市与夏令时，但 Windows 本机 Python 和 Git（UCRT）会误读带 `/` 的 IANA 名称。
- `Get-Date` 和 `Get-TimeZone` 仍反映 Windows 系统时区。可用 `Get-Culture` 和 `Get-UICulture` 核对 PowerShell 区域，用 `node -p "Intl.DateTimeFormat().resolvedOptions().timeZone"` 核对子进程时区。部分程序自行决定界面和格式化语言，本机 Node.js 的默认 Intl 语言仍为 `zh-CN`。

### 右下角状态托盘与一体化配置窗口

- **状态严格同步与意外停服守护**：`xq_wintun on` 时以当前普通用户启动托盘（无需额外 UAC），正常运行图标为青绿渐变 `XQ` 徽标（Windows 11 首次出现若收在任务栏右下角 `^` 溢出面板中，拖出一次即可常驻外显）；服务运行中但磁盘 `app-config.json` 尚未重载时，配置窗口左上角状态卡片变为琥珀色「配置待重载」。托盘严格区分**主动停服**与**意外停摆**：
  - `xq_wintun off` 在 UAC 获批后、停服前通过当前登录会话的命名事件通知托盘。服务停止后托盘安静退出。若配置窗口开着，托盘改用灰蓝琥珀 `XQ` 图标，关窗后才退出。托盘右键菜单「关闭 xq_wintun (停止服务)」遇到未保存的编辑会先询问，停服成功后托盘退出，配置窗口随之关闭。在配置窗口点「停止服务」，停服后窗口和托盘都保留，托盘同样改用灰蓝琥珀图标，关窗后退出。后两种操作都不用命名事件，取消 UAC 或停服失败时均不关闭窗口或托盘。
  - 若 `ProxiFyreService` 非预期停止（如服务崩溃或被外部强杀）且当前登录会话仍有存活的 `[TUN]` 进程树（`xq-tun-run.exe`），托盘经 1 个轮询周期（2 秒，过滤外部命令行瞬态重启）后**自动锁定留驻**，切换为灰蓝琥珀 `XQ` 图标并弹出一次 Windows 原生告警气泡，同时将右键菜单切换为「重新启动服务」与「退出托盘」，直到服务重新运行、所有 `[TUN]` 会话全部退出或用户执行 `xq_wintun off` 才收起。
  - 服务仍在运行但子进程跟踪中断时（连续 3 次轮询都查不到 ETW 会话），托盘变为灰蓝琥珀图标并弹出一次告警，配置窗口的状态卡片显示「子进程跟踪中断」。这时从托盘打开终端，会先询问是否重启服务。恢复后图标自动变回正常。
- **托盘不随终端退出**。`xq_wintun on`、`ui`、`tray`、`shell`、`run`、`start` 和 `install.ps1` 用同一个函数启动托盘，由桌面 `explorer.exe` 创建进程，托盘不是当前终端的子进程。部分 IDE 集成终端、AI CLI 和自动化会话关闭时会结束自己 Job Object 中的全部进程，托盘不受影响。在 `[TUN]` 会话中执行时，托盘也不会进入透明代理进程树，不继承该窗口的临时环境变量。
  - **启动条件**：只认当前登录会话里的托盘进程。`ui` 以外的命令在已有托盘时不做任何事；`ProxiFyreService` 不在运行或启动中时，也不启动托盘，因为不带 `--open` 的托盘会立即退出。`ui` 不看服务状态，可在服务停止时打开配置窗口。
  - **唤醒已运行的托盘**：托盘已运行时，`ui` 通过命名事件唤醒配置窗口。事件没有应答机制，托盘建立事件后即使界面卡住，命令也照常结束。托盘进程还在、3 秒内却打不开唤醒事件时（例如托盘卡在启动或退出阶段，或它以管理员身份运行而当前终端没有），只给出提示，不再另起一个，因为新托盘会被单实例保护挡下并立即退出。托盘在等待期间退出的，就重新启动。`ui` 启动托盘后（经 explorer 或从终端）也会再发一次唤醒信号：另一个命令同时启动的托盘若先拿到单实例保护，本次带 `--open` 的副本会立即退出，配置窗口仍由这次信号打开。信号落空且已没有托盘进程时，说明托盘启动后随即退出，命令会给出提示。托盘正在退出时（例如刚执行过 `xq_wintun off`），信号可能落空，`ui` 以外的命令也可能把它当成仍在运行而不启动新托盘；这段时间很短，再执行一次即可。
  - **explorer 启动失败时**：explorer 不可用、调用出错，或 3 秒内没看到新的托盘进程，都算启动失败。如果这期间另一个命令已经启动了托盘，就沿用它，`ui` 会唤醒它的配置窗口，唤不醒时同样只提示。`ui` 以外的命令在服务已经停止时就此结束。其余情况（包括那个托盘在 `ui` 唤醒期间退出）改由当前终端在用户目录下启动，并提示三点：关闭终端可能连带结束托盘，托盘会继承该窗口的环境变量，在 `[TUN]` 窗口中还会进入透明代理进程树。这一步也失败时只给出提示，不中断 `shell`、`run` 或安装。
  - **重新运行 `install.ps1`** 会在替换托盘前结束当前会话的旧托盘。安装成功或中途失败后，只要服务仍在运行，安装器都会尝试恢复由它关闭的托盘。若没有恢复，可执行 `xq_wintun tray`。
- **双击托盘图标（或运行 `xq_wintun ui`）** 打开一体化配置窗口（跟随 Windows 11 系统深浅色自动适配，左侧导航栏可切换「概览与上游」「代理程序」「排除列表」「高级 JSON」「多路路由」「活跃会话」，支持 `Ctrl+1~6` 切页、`Ctrl+S` 保存重载、`F5` 重读磁盘）：
  1. **概览与上游配置**：可自由填写默认代理地址与端口，或点击「填入预设」胶囊（本机全局 `127.0.0.1:3066`、本机规则 `127.0.0.1:7897`、v2rayN 混合 `127.0.0.1:16880`）。**点击预设仅填入输入框，不立即生效**，需点击底部「保存并刷新重加载」才会应用；胶囊高亮仅标记当前磁盘实际生效的上游。点击 **「立即探测」** 异步测试 SOCKS5 TCP、`UDP ASSOCIATE`、HTTP 混合能力，并经 `icanhazip.com` 单次查询当前公网出口 IP 与归属国家（如 `US · 美国`），点击出口 IP 卡片可一键复制。下方摘要卡片支持直接打开默认 / `TUN:US` / `TUN:SG` 透明代理终端、启动或停止 `ProxiFyreService` 及唤起 `ProxiFyreUI`；左侧边栏底部常驻「打开配置所在目录」入口。

     **「端到端自检」** 位于「多路路由」页顶部，与槽位列表和节点切换操作相邻。在后台以普通权限运行 `xq_wintun route verify -Json`，结果直接显示在槽位列表的「出口」（上游出口的国家）和「自检」两列。悬停某行可查看该槽位的上游出口、`[TUN]` 出口、端到端与国家检查及说明。按钮旁的摘要显示自检时间、主出口结果和各槽位 PASS / WARN / FAIL 数量，悬停摘要可查看主出口的同类详情。IP 自动脱敏，「复制结果」可复制脱敏后的完整表格。一次只运行一轮，超过 60 秒会结束本次自检。成功执行「立即热切换」后，托盘会在后台只复查该槽位，期间「自检」列显示「复查中」。若托盘提示自身位于 `[TUN]` 进程树内，其他槽位的探测也可能走当前出口，请从开始菜单重新启动托盘后再检。

     **「活跃会话」** 是左侧独立页面（`Ctrl+6`）。页面上方显示活跃 `[TUN]` 会话列表，下方显示所选会话的进程树，包括缩进名称、PID 和启动时间。页面可见且窗口显示时约每 5 秒刷新。当前 Windows 登录会话的每个启动壳占一行，列出主出口或槽位别名、端口、启动壳 PID、运行时长、直接子程序及子孙进程总数。重名程序合并显示为 `pwsh×2`，嵌套启动壳单独计数。**只有启动壳存活时才能看到对应会话**。面板只展示进程关系，实际出口请用端到端自检确认。页面为只读，不会停止或结束进程。
  2. **单规则编辑与槽位保护**。在「代理程序」或「排除列表」页可点「+ 程序文件」「+ 运行中进程」（弹窗支持 `Ctrl+F` 实时筛选）「+ 文件夹」，也可在顶部输入框回车手动添加，或**直接从资源管理器拖入 `.exe` / 文件夹**（文件夹自动规范为 `目录\**` 含子目录）。列表条目支持右键「复制路径」「在资源管理器中定位」「移除所选」。添加系统目录或可能匹配终端宿主的条目时会提示确认。「移除所选」会一并清除同一列表中仅大小写不同的重复项。启动壳必须保留。普通页保存默认主规则 `proxies[0]` 时会自动完整保留由多路路由管理的后续槽位 `proxies[1..N]`。
  3. **多路路由管理（`Ctrl+5`）**：自动经 Clash Verge Rev 本地 Named Pipe（无需手动开启 TCP 控制端口，亦支持 `routes.json` 指定标准 Clash HTTP API）连接 Mihomo 控制面，直观展示 8 个预留槽位（`us`/`sg`/`jp`/`hk`/`de`/`uk`/`kr` 对应 `美国出口`..`韩国出口` + `v2rayn`）的端口、中文分组、当前上游节点、延迟、默认地区、ProxiFyre 同步状态，以及最近一次端到端自检的出口国家与结果。支持一键**刷新状态 / 刷新订阅 / 全部测速 / 同步槽位到 ProxiFyre**，选中任意槽位可在底部按关键词过滤节点并**免 UAC 立即热切换**、修改别名与默认地区，或直接打开该路由专属的透明代理终端。
  4. **校验与保存**。「高级 JSON」页提供「格式化 JSON」与内联式「仅校验 JSON」（直接在工具栏提示结果，不弹模态窗打断编辑），支持多条 `proxies[]` 规则逐条强校验与跨规则 `appNames` 冲突检测。`excludes` 可省略或使用空数组，提供时必须是非空白字符串组成的数组，字段名须小写。普通页地址或端口无效时会阻止保存。关闭窗口或重新读取磁盘前会检查未保存的编辑，包括仍在输入中的端口。
  5. **保存与恢复**。托盘内部一次只执行一个提权操作，后台调用标准安装路径 `%ProgramFiles%\PowerShell\7\pwsh.exe`。命令行同步等待结果。托盘保存、安装、卸载和 `route sync-pf` 共用配置锁。托盘保存与 `route sync-pf` 在锁内分别校验待写内容与磁盘原文件的 SHA-256。若文件已被其他程序修改，请先重新读取。已有 `.bak` 时，原文件先暂存为 `.rollback`，操作成功后才更新 `.bak`。重载或更新备份失败时尝试恢复原配置并保留历史 `.bak`。若服务原先在运行，托盘保存与 `route sync-pf` 回滚后都会尝试让服务重载原配置。若托盘保存时启动了原先已停止的服务，回滚后会再次停服并等待停止完成。若期间另有写入、回滚或服务恢复失败，请先检查恢复文件和服务状态。原配置和服务状态都恢复后，可以直接重试。保存别名前会重新读取 `routes.json`。

     提权进程启动 60 秒后仍在执行时，托盘会提醒等待。进程结束前，配置窗口保持可见，按钮仍锁定。确认仅退出托盘后，后台任务可能继续，再次操作前请检查服务状态并重新读取配置。`xq_wintun off` 在 UAC 获批后通知托盘，若其他管理员账户无法发送事件，停服成功后由调用窗口补发。
  6. **右键托盘菜单**：「打开透明代理终端」子菜单除「默认」「US」「SG」外，还会动态列出全部已同步到 `ProxiFyre` 的多路路由入口（如 `us (:17001)`、`jp (:17003)`、`v2rayn (:16880)`），分别在新窗口执行对应的 `xq_wintun shell [-Route <别名>]` 命令。托盘用 `pwsh.exe` 加载 `%LOCALAPPDATA%\xq-wintun\xq_wintun.ps1`，找不到 PowerShell 7、找不到该脚本或脚本版本不匹配时会弹窗报错。新窗口不继承托盘进程可能带有的会话标记、地区和路由变量，子会话结束后窗口随之关闭。另有仅重启服务重载、唤起官方完整 `ProxiFyreUI.exe`（查看实时日志流等）及一键关闭 `xq_wintun`。

### 多路可调端口路由（Clash Verge Rev / Mihomo + v2rayN）

当需要**同时开启多个终端/工具窗口，各自走不同国家或节点出口**（且随时热切换节点而不重启 `ProxiFyreService`、不弹 UAC）时，可使用多路路由模块：

- **工作原理（预留槽位池 + 零 UAC 热切换）**：
  - 在 Clash Verge Rev 中导入[多路模板](mihomo/mihomo-profile.template.yaml)，替换订阅地址和域名。**首次使用先给要用的组选择节点：`7897` 用 `default`，主出口 `3066`、`4066` 和 `17001` 用 `美国出口`，其他槽位用各自的国家组**。八个手选组都以 `REJECT` 兜底。订阅为空或节点失效时，请重新选择节点。`7897` 上优先分流的 Claude / Anthropic、相关第三方服务、NTP、对应 IP 段和 ASN，以及末尾的 `MATCH`，都依赖 `default`。订阅与内网直连规则，以及未命中上述规则的国内直连规则仍生效。`3066` 和 `4066` 不分流，与 `17001` 同走 `美国出口`。
  - 国家组对应 `17001..17007`，另有 `v2rayN` 本地混合端口 `127.0.0.1:16880`。本方案假定本机接入的网络（包括局域网和 WSL 网段）均可信。局域网端口保持免认证，按实际可信网段配置 `lan-allowed-ips`。该设置只限制 TCP 来源，不限制混合监听端口的 SOCKS5 UDP 中继。非回环来源经 `7897` 直接访问回环地址、未指定地址或 `localhost` 会被拒绝，这也适用于 WSL 客户端。本机回环来源不受这条规则影响。
  - `0.0.0.0` 在 Windows 上实际是双栈监听，也包括本机的公网 IPv6 地址，而 UDP 不检查来源。外网能否连进来取决于路由器和运营商，换网络后可能不同。建议再用防火墙只放行可信网段。启动 Clash Verge 后在管理员 PowerShell 中执行，网段与 `lan-allowed-ips` 保持一致：
    ```powershell
    $mihomo = @(Get-Process verge-mihomo*)[0].Path
    Get-NetFirewallApplicationFilter -Program $mihomo | Get-NetFirewallRule |
        Where-Object { $_.Direction -eq 'Inbound' -and $_.Action -eq 'Allow' } |
        Set-NetFirewallRule -EdgeTraversalPolicy Block -RemoteAddress 192.168.1.0/24,172.16.0.0/12 -PassThru |
        Get-NetFirewallAddressFilter | Format-List RemoteAddress
    ```
    应列出每条规则新的来源网段，报错或没有输出时说明没有找到规则。规则按程序路径区分，启用或停用 Clash Verge 的服务模式后内核换了目录，需要重新执行。本机回环流量不经过防火墙规则，`[TUN]` 会话不受影响。
  - `7897` 的首条规则只看目标地址本身：IP 条件带 `no-resolve`，匹配时不解析域名，局域网和 WSL 客户端不会多一次本机 DNS 查询。解析到回环地址并按规则直连的域名不在拦截范围内，目标被嗅探改写为这类域名的连接也一样。以 IP 访问的私网地址（`10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`）按后面的直连规则处理，局域网和 WSL 客户端可经 `7897` 访问这些地址。
  - `routes.json` 只写 `controller` 时沿用默认槽位，也可附带 `defaultRoute`。`route default` 保留精简格式，修改别名会写出完整槽位。显式 `routes` 必须为非空数组。
  - `shell`、`run`、`start` 在确认所用策略组处于 `REJECT`、`REJECT-DROP` 或 `COMPATIBLE` 时拒绝启动。继承槽位按端口查询。主出口仅在 `127.0.0.1:3066` 或 `127.0.0.1:4066` 由 Mihomo 监听时检查 us 槽位（`17001`）所绑定的策略组（默认 `美国出口`），避免影响 Karing。无法确认归属或控制器不可用时，只能检查上游握手。
  - 执行一次 `xq_wintun route sync-pf`（仅此次需要 1 次 UAC）后，`ProxiFyre` 的 `app-config.json` 保留原 `proxies[0]`（默认 `127.0.0.1:3066` 及用户自加程序如 `ms-teams.exe`）不变，同时在其后一次性追加 8 条独立槽位规则，每条规则绑定各自的驻留启动壳副本 `%LOCALAPPDATA%\xq-wintun\routes\xq-tun-run-<port>.exe`，并在 `excludes` 中自动补齐 `verge-mihomo.exe`、`verge-mihomo-alpha.exe`、`mihomo.exe`、`clash-verge.exe` 防止环路。
  - 节点源 `my-sub` 使用 `interval: 0`，已有可用缓存时仅手动刷新。首次使用或缺少可用缓存时，内核仍可能下载节点。有缓存时，在 Clash Verge 中点击「重新激活订阅」、重新选择配置或重启内核，内核都只从本地缓存读取节点，不会重新下载订阅。订阅源有变动（例如增删节点）时，执行下面的命令更新节点：
    ```powershell
    xq_wintun route refresh    # 重新下载全部 HTTP 节点源并更新节点列表
    ```
    也可以在 Clash Verge 的「代理」页刷新「代理提供者」中的 `my-sub`。节点健康检查保留按需模式（`lazy: true`），间隔为 30 分钟（`1800` 秒）。
  - 路由别名、默认地区等元数据保存在 `%LOCALAPPDATA%\xq-wintun\routes.json`。切换节点、测速和刷新订阅通过本机 Mihomo 控制接口完成，无需 UAC 或重启服务。切换节点后，同一槽位的新连接使用新出口。Clash Verge 重启后会恢复它自己记录的节点（依据其源码和日志，未做重启实测），要长期使用某个节点，请在 Clash Verge 的「代理」页选择它。托盘在「立即热切换」成功后会在后台自动复查该槽位，并更新「多路路由」页的出口与自检结果。
  - **生命周期边界**：`xq_wintun on` / `off` 仅启停 `ProxiFyreService` 与状态托盘，不会强关常驻的 Clash Verge Rev 客户端。

1. **导入多端口模板到 Clash Verge Rev**：
   - 将仓库中的 [`mihomo/mihomo-profile.template.yaml`](mihomo/mihomo-profile.template.yaml) 复制一份到本地（不要把私人订阅 URL 写回仓库），替换其中的 `<YOUR_SUBSCRIPTION_URL>` 与 `<YOUR_SUBSCRIPTION_HOST>`，导入 Clash Verge Rev 并设为当前 Profile。模板通过 Mihomo 原生 `proxy-providers` 兼容 Base64 编码的个人订阅（`Vless`/`Hysteria2`/`Trojan`/`SS` 等），通过 `proxy: DIRECT` 防止冷启动拉取订阅自锁，并内置 `override-expr` 自动为所有 VLESS + REALITY 节点注入 `reality-opts.support-x25519mlkem768: true` 以兼容新版 Xray-core 后量子握手要求。
2. **一次性同步 8 个槽位到 `ProxiFyre`**（或打开托盘第 5 页点击「同步槽位到 ProxiFyre」）：
   ```powershell
   xq_wintun route sync-pf
   ```
3. **日常免 UAC 路由管理与并行使用**：
   ```powershell
   xq_wintun route list                    # 查看全部 8 个槽位、中文分组、当前节点、延迟与 PF 同步状态
   xq_wintun route nodes [关键词]          # 列出 Mihomo 可选上游节点（含协议类型与历史延迟）
   xq_wintun route ping all                # 并发测速全部节点并按延迟排序（也支持 route ping <节点|别名>）
   xq_wintun route verify                  # 按主出口、routes.json 中各槽位的顺序检查，缺少文件时只查主出口
   xq_wintun route verify main us 17002    # 只查主出口、us 和端口 17002 的槽位，别名不区分大小写
   xq_wintun route verify uk -Json         # 输出一行含完整 IP 的 ASCII JSON
   xq_wintun route set us SG-VLESS         # 模糊/精确匹配节点名，免 UAC 秒切 us 槽位出口（已启用的 3066/4066 与 us 同组，出口随之切换）
   xq_wintun route alias kr kr-work -Region US   # 免 UAC 重命名槽位别名并设默认地区
   xq_wintun route default us              # 免 UAC 指定无参 xq_wintun shell 默认走 us 槽位及其默认地区（none 可恢复主出口 3066）
   xq_wintun route refresh                 # 重新下载 HTTP 订阅节点源并更新节点（订阅增删节点后执行）

   # 并行开启不同出口的透明代理窗口或单次命令（-Route 与 -Port 互斥）
   xq_wintun shell -Route us               # 走 us 槽位（17001），并自动应用其默认地区 US -> 提示符 [TUN:us]
   xq_wintun shell -Route jp -US           # 走 jp 槽位（17003）但覆盖地区为 US -> 提示符 [TUN:jp|US]
   xq_wintun shell -Route jp -NoEnv        # 走 jp 槽位（17003），彻底清空父窗口代理变量
   xq_wintun shell -Route us -NoRegion     # 仅走 us 槽位出口，清除槽位默认地区/时区
   xq_wintun run -Route v2rayn -NoEnv curl.exe -s https://icanhazip.com
   xq_wintun start -Port 17002 "D:\...\Code.exe" --user-data-dir "$env:USERPROFILE\.vscode-sg"
   ```
   > 命令行指定的地区或 `-NoRegion` 都优先于 `routes.json` 中的槽位默认地区，两者同时指定会报错。两者都未指定时沿用槽位默认地区，槽位未设则不指定地区。在自定义槽位 `[TUN:<route>]` 会话内执行不带 `-Route`/`-Port` 的 `xq_wintun run`/`start`/`shell` 会自动沿用当前槽位启动壳与端口（槽位规则或启动壳缺失时直接报错拒绝回落主出口）；为保持环境变量、提示符与进程树一致，不支持在会话内嵌套显式切换不同的 `-Route`/`-Port`（请先 `exit` 返回普通窗口）。
4. **全面由 Clash Verge Rev 接管全局与分流（推荐默认方案）**：
   - Clash Verge Rev 默认主端口 `7897` 负责**带规则分流**（指定服务优先走 `default`，其余按国内直连、海外代理分流），取消模板末尾 `3066`（仅本机 `127.0.0.1` 全局，不分流）与 `4066`（局域网/WSL `0.0.0.0` 全局，不分流）注释后即可一套内核覆盖全部端口，这两个端口与 `17001` 同走 `美国出口`。若尚在从 Karing 过渡期并行运行，可先保持 `3066/4066` 注释待停用 Karing 后再取消并重载。
   - `7897` 的分流规则在订阅和内网例外之后、`GEOSITE,CN` 与 `GEOIP,CN` 之前匹配 Claude / Anthropic、相关第三方服务、`GEOSITE,category-ntp` 以及 IP 段和 ASN。关键词 `datadog`、`sentry`、`sift` 会匹配其他应用访问的同名域名片段。IP 段和 ASN 使用 `no-resolve`。已有配置若沿用 `默认总代理`，合并规则时请将目标组名换成该名称。已启用 `3066`、`4066` 的旧配置，还要把这两个监听的 `proxy` 从原来的默认组改为 `美国出口`：`xq_wintun` 启动前按 us 槽位（`17001`）所绑定的策略组检查主出口，`route set us` 也只切换该组，两个端口留在旧组上时，检查和切换都对不上实际出口。
   - 建议在 Clash Verge Rev 界面开启「开机自启」（避免开机后未手动启动客户端导致 `[TUN]` 会话连不上游）。接入不可信网络时，请自行收窄监听地址或过滤这些端口的入站流量。

### 用普通权限检查透明出口和国家

在普通 PowerShell 窗口运行 `xq_wintun route verify [<别名|端口|main> ...] [-Json]`，也可以在托盘「多路路由」页点击「端到端自检」。命令读取磁盘配置，不启动或重载服务。**在 `[TUN]` 窗口内只对当前出口做端到端比对**，直接从当前进程树启动探测，槽位未同步或缺少副本时也照常比对。其他目标仍检查上游和国家，透明路径标为 `SKIP`。要检查所有透明路径，请使用普通窗口或从桌面启动的托盘。

- 先并发检查各目标的 SOCKS5 TCP 握手和 `UDP ASSOCIATE`，每个目标限时 2 秒。握手失败时跳过该目标的公网请求。通过后并发查询显式 SOCKS5 上游和经对应启动壳的透明路径出口。上游探测先在本机解析目标地址，再使用 `socks5://` 和 `-4` 连接；本机透明探测也由 `curl -4` 通过 IPv4 连接。每次请求限时 6 秒，先查 `api.country.is`，失败的请求再并发查 `icanhazip.com`。两种路径的出口都接受 IPv4 和 IPv6。
- 两个出口 IP（按规范化后的地址文本）一致时端到端检查为 `PASS`。透明出口不同或查不到时为 `FAIL`。若地址族不同，结果为 `FAIL`。本机透明探测使用 `curl -4` 通过 IPv4 连接，因此透明出口为 IPv4 而上游出口为 IPv6 时，最可能是透明路径未经过上游。两条路径本应走同一节点，所以经上游查不到出口、透明路径却能访问公网时也是 `FAIL`。出现这些情况时，请排查 ETW 子进程跟踪、规则丢失或静默直连。服务未运行、配置无效或待重载时跳过比对。在普通窗口中，槽位未同步或启动壳缺失时也跳过，可执行 `xq_wintun route sync-pf`。上游握手失败，或上游和透明路径都查不到出口时，同样跳过比对。
- 国家检查按上游出口与槽位的 `region` 比较，英国 `UK` 对应 `GB`。主出口和未设地区的槽位跳过此项。仅查到 IP 时国家为 `UNKNOWN`。国家不符时请核对节点，可用 `xq_wintun route set <别名> <节点>` 切换 Mihomo 节点后复查。
- 端到端检查或国家检查失败时，该目标的结果为 `FAIL`。端到端比对通过为 `PASS`。上游不可用时，经该出口的连接会直接失败，不会回落直连，结果为 `WARN`。上游可用但跳过比对时也是 `WARN`。读不到主出口地址时为 `SKIP`。任一目标为 `FAIL` 或命令出错时，`$LASTEXITCODE` 为 `1`，其余为 `0`。`WARN` 和 `SKIP` 不计入失败，请结合每行说明判断哪些出口已通过端到端比对。

默认表格掩去 IP 后两段（IPv6 保留前两组）。`-Json` 输出单行 ASCII JSON，**包含完整 IP**，分享前请脱敏。格式版本 `version` 为 `2`，`service` 表示服务状态，`inSession` 表示是否在 `[TUN]` 会话内，`targets` 数组每个目标一项。未知目标等命令错误会返回顶层 `error` 字段。

| 目标字段 | 含义 |
| --- | --- |
| `name`、`host`、`port` | 目标名（主出口为 `main`）、上游地址和端口 |
| `region`、`expectedCountry` | 槽位地区及对应国家代码，例如 `UK` 和 `GB` |
| `upstream`、`upstreamIp`、`country` | 上游检查结果、上游出口 IP（IPv4 或 IPv6）和实际国家代码 |
| `tunIp`、`endToEnd`、`countryCheck` | 透明出口 IP（IPv4 或 IPv6）、端到端比对结果和国家检查结果 |
| `result`、`note` | 目标总结果及说明 |

### 让 VS Code 或其他 IDE 整个进入 `xq_wintun`

注意现代 IDE（VS Code、Cursor、Kiro、JetBrains 等）具有**单实例合并机制**：若后台已运行着普通直连的 `Code.exe`，直接再启动 `Code.exe` 只会把请求转给旧直连主进程后秒退。两种可靠用法：

1. **按需临时拉起（不改 `app-config.json`）**：
   - 先彻底退出已打开的该 IDE，执行 `xq_wintun start "D:\devtools\Microsoft VS Code\Code.exe"`（注意传 `.exe` 而非 `code.cmd`）；
   - 或不关闭现有直连 VS Code，用独立数据目录双开一个并存的“代理版 VS Code”：
     ```powershell
     xq_wintun start "D:\devtools\Microsoft VS Code\Code.exe" --user-data-dir "$env:USERPROFILE\.vscode-tun"
     ```
2. **常驻规则模式**。打开托盘配置窗，在「代理程序」页点「+ 程序文件」或直接拖入 IDE 主程序，或从「+ 运行中进程」选择已打开的 IDE。点「保存并刷新重加载」，再重新启动 IDE。

一键卸载与回退：

```powershell
# 卸载 ProxiFyre 与 WinpkFilter 驱动并恢复原有的 ProxifierDrv 服务，默认保留 app-config.json / .bak / logs / routes.json 和 ProxiFyreUI 个人设置（%LOCALAPPDATA%\ProxiFyreUI），加 -PurgeConfig 可一并清除。
# 停服或卸载 ProxiFyre 失败会跳过配置清理、驱动卸载和服务恢复。驱动卸载失败也会跳过恢复。
pwsh -NoProfile -File .\WIKI\WIN_PROXIFYRE\scripts\uninstall.ps1 -RemoveDriver -RestoreProxifier
```

## 已知限制与边界

- **服务停止后，透明代理不再接管新连接**。本方案没有服务崩溃时在防火墙层自动阻断出站流量的机制（WFP 在 NDIS 之前，不能叠加防火墙出站封锁）。2026-12-15 真机强杀 `ProxiFyre.exe` 实测：原有经本地重定向监听器建立的 TCP 连接不会静默转为直连，而是因本地代理对端消失报错断开；服务停摆期间新建连接不再经 NDIS 接管（按宿主直连或应用/环境变量指定的显式代理发出）。若当前会话仍有 `xq-tun-run*.exe` 存活，右下角托盘会留驻变更为琥珀色 `XQ` 图标并弹出原生告警气泡，终端下次渲染提示符变为红色 `[TUN-OFF]`（或 `[TUN:us-OFF]` 等）。`xq_wintun off` 不关闭已打开的子会话，也不清除显式代理设置；`xq_wintun status` 在会话内显示 `OFF`，在会话外显示 `OUTSIDE`，两者都不代表实际公网出口。若仅上游代理（Clash Verge / v2rayN / Karing）断开而服务仍在运行，匹配的 TCP/UDP 连接会失败（不回落直连）。
- **服务重启与自检范围**。子进程树归属依赖 `ProxiFyreProcessTree` ETW 会话。服务显示 `Running` 时仍可能出现未匹配的连接。`xq_wintun status` 在普通权限下就能检查这个会话：服务在运行而会话不存在时，「ETW 进程树会话」一项显示红色 `Not running`，此时新启动的 `[TUN]` 子进程会直连，需要重启服务并重开 `[TUN]` 窗口；查询失败时显示 `UNVERIFIED`。`shell`、`run`、`start` 启动前也会检查，确认中断就拒绝启动，查询失败只提醒；`on` 启动服务后同样检查一次。服务启动后约 1 秒才建立会话，所以查不到时会继续查几秒再下结论。已经打开的 `[TUN]` 窗口无法拦截，由托盘告警。普通权限运行 `xq_wintun status -Verify` 会优先用系统 `curl.exe` 比对 IPv4 或 IPv6 出口。上游探测先在本机解析目标地址后通过 `socks5://` 发送，本机透明探测使用 `curl -4` 通过 IPv4 连接。若磁盘配置尚未重载，会跳过比对并提示重载。对照请求忽略 `NO_PROXY`、curl 配置文件和环境代理。另一请求在当前 `[TUN]` 窗口中直接创建子进程，普通窗口则使用新启动壳。`PASS` 只表示本次两个出口一致，不能证明已有程序、其他进程树、UDP、IPv6 或 ETW 持续正常。服务重启时 UDP 可能直连，旧进程也可能丢失继承关系，建议重开关键会话。
- **TCP 空闲约 5 分钟会断开**：2026-12-16 真机实测通过 ProxiFyre 转发的 TCP 连接空闲 330 秒后再发数据会断开（空闲 200 秒正常）。SSH、数据库等长连接建议开启应用层保活（例如在 `~/.ssh/config` 中设置 `ServerAliveInterval 60`）。
- **ICMP（如 `ping`）不走代理**：ProxiFyre 仅代理 IPv4 TCP 与 UDP，ICMP 回显流量不受接管、走系统直连，不能用 `ping` 验证代理连通性。
- **DNS 53 端口一律明文直连（设计取舍）**：默认 `dns.mode: "Direct"` 下，不仅是系统 `svchost (Dnscache)`，会话内任意程序发往 53 端口的明文 DNS 查询都会直连发出（域名本身会暴露给本地网络或运营商），拿回 IP 后的实际 TCP/UDP 数据连接再由 ProxiFyre 透明转发走代理。不建议改成 `dns.mode: "Proxy"`，因为那是整机 DNS 策略，上游代理一旦停止会导致宿主机全部程序断解析。2026-12-15 真机双态对照实测：若目标域名在本地 DNS 被污染为**不可达/错误公网 IPv4**，HTTPS 流量经包层送达上游后可由 TLS SNI 嗅探自动修正目标域名并正常返回（以不可达公网测试地址 `198.51.100.1:443` + `SNI=icanhazip.com` 实测返回 `200 OK`）；但若被污染为 **`127.0.0.1` / `0.0.0.0` / 私网地址**（命中本地或 `bypassLan` 直接拒绝）或本地直接返回 **`NXDOMAIN`**（应用程序不发起连接），纯包层转发无法救回，此时需配合工具自身的显式代理参数走代理端远程解析。
- **引擎日志不能作为存活健康检查**：真机观察到 `ProxiFyre` 日志文件可能在服务仍正常转发期间停止追加写入，不能以日志更新时间判断转发是否正常。
- **脱离进程树的外部守护进程**：通过 Windows 服务、计划任务、`explorer.exe` / COM 代理启动，或在 `xq_wintun` 之外早已启动的后台守护进程不在 `xq-tun-run*.exe` 子进程树下，不会被自动接管。
- **超大 IPv6 分片 UDP 包**：ProxiFyre 官方说明对分片 IPv6 数据报放行直通以避免改写残缺分片；常规 TCP 与遵循 Path MTU 的 QUIC 不受影响。
- **显式代理可能改变局域网请求的路径**。默认配置用 `bypassLan: true` 放行私网连接。TUN 无需设置代理环境变量。父窗口若已有这些变量，可用 `xq_wintun shell -NoEnv` 启动新会话。
- **双驱动与游戏反作弊注意点**：不建议将 `ProxifierDrv`（WFP 驱动）与 `NDISRD`（NDIS LWF 驱动）长期同时启用拦截同一批流量。运行带强内核反作弊（如 ACE、Vanguard、EAC）的游戏前，建议执行 `xq_wintun off` 停止 `ProxiFyreService`；若特定反作弊对已加载的 `NDISRD` 驱动本身报警，可用 `uninstall.ps1 -RemoveDriver` 卸载驱动。
- **宿主机目录权限边界**：启动壳、托盘、`xq_wintun.ps1`、`routes.json` 与 Clash Verge `profiles` 均位于当前用户可写目录；若在本机运行具备用户目录写权限的第三方沙箱或低信任代码，请另行在 Windows ACL 层收窄其写权限。

## 离线回归测试

在仓库根目录使用 PowerShell 7.3 或更高版本运行[离线测试](../../tests/test_win_proxifyre.ps1)，该套件会调用 `tests/test_win_diag_update.ps1`。测试使用临时配置目录和独立的安装锁、配置锁，隔离本机 Clash Verge 配置与控制器环境变量。测试模拟服务，在临时目录编译启动壳与状态托盘。服务缺失或未运行时，检查 `shell` / `run` / `start` 是否拒绝启动；子进程跟踪中断时同样拒绝，无法确认时照常启动并提醒。配置无效、上游 TCP 握手失败或 `UDP ASSOCIATE` 失败时，检查这三条命令和 `on` 是否都拒绝执行。还会检查服务开关、`status` 对 ETW 会话的判断、配置未重载（Stale Config）警告与启动拦截、`off` 主动停服通知事件、PowerShell 动态 `Tab` 参数补全（含 `route`、`diag`、`update`、自定义槽位别名与端口、词中光标、引号包裹与 `run` 文件路径回退）、地区与多路路由会话（`-Route`/`-Port`/`-NoRegion`、空白 fail-closed、禁止嵌套跨路由切换）、双端（PowerShell 与 C#）真实回环 HTTP 与 Named Pipe Mihomo API 替身（含 UTF-8 中文/含 `+` 节点名、YAML 标量解析与空 `secret:` 防跨行吞噬、强制绕过代理校验、`VoidTaskResult` 管道纯净性及 `.NET Framework 4.x` 静默管道 `CancelIoEx` 超时中断验证）、父窗口环境恢复以及批处理和原生命令的参数传递。[托盘行为测试](../../tests/test_win_tray.cs)与 PowerShell 共用 35 项配置样例（含多规则逐条强校验与跨规则 `appNames` 冲突检测），核对两端的校验结果，并检查端口、配置修复、多槽位幂等合并与启动壳同步、JSON 格式化、拖放路径规范化、出口国家解析、列表编辑、启动壳保护、Session 0 服务进程启动时间免提权查询（含 PID 复用自愈）与意外停服防抖留驻状态机等行为；还会用真实 `pwsh` 对替身脚本执行托盘打开终端与端到端自检的命令行（脚本路径含空格、直单引号和 `‘ ’ ‚ ‛` 等弯单引号），核对地区/路由参数、环境变量清理和 `# xq_wintun-tray-api: 5` 脚本版本标记。回归还覆盖 `NO_PROXY=*`、会话内外不同的探测路径、长时间等待期间的任务收尾和配置重载或备份更新失败后的回滚、恢复原服务状态与重试。

`route verify` 的离线回归用临时编译的启动壳和 curl 替身检查并发、两轮探测、出口不一致、上游失效时的泄漏判定、国家匹配与英国代码转换、服务和配置异常、槽位同步与启动壳缺失、会话内的检查范围、目标筛选、单行 ASCII JSON 和退出码。托盘测试还用进程快照样例检查嵌套启动壳、PID 复用、循环父链、跨登录会话过滤、未知端口、排序和同名程序计数，并检查自检结果解析、非 ASCII 名称、额外输出、错误和无效 JSON。

[安装与卸载回归](../../tests/test_win_install.ps1) 在临时目录执行安装和卸载脚本，用替身模拟下载、MSI、托盘和服务操作，检查驱动和 ProxiFyre 的升级版本阈值、配置保留、重置、备份、槽位启动壳占用拦截与升级自动刷新，MSI 失败或被 Ctrl+C 中断后的恢复，另一个提权安装仍在运行时的拦截与遗弃安装锁的接管，以及名称含方括号的缓存目录。卸载测试还检查执行顺序、缺失或无效的 MSI 卸载项、重复卸载，以及失败后跳过后续步骤和保留本地文件。[SOCKS5 回归](../../tests/test_win_socks.ps1) 在本机回环上测试分段响应、截断、超时、HTTP 混合端口判断以及 CONNECT 后的数据边界，不访问公网。

托盘启动部分模拟服务和进程，检查以下情况：
- `ui` 在托盘已运行时直接唤醒，其他命令什么都不做；
- 托盘不响应时只提示，等待期间退出则重新启动；
- 未运行时交给桌面 explorer 启动；`ui` 启动托盘后（经 explorer 或从终端）再发一次唤醒信号，托盘随即退出时给出提示；
- 服务未运行时只有 `ui` 启动托盘，explorer 启动失败时 `ui` 仍改由终端启动；
- explorer 启动失败时，若其他命令已启动托盘就沿用，那个托盘在唤醒期间退出则改由终端启动；
- explorer 启动失败、服务又已停止时，`ui` 以外的命令不再从终端启动托盘；
- 其余情况改由当前终端在用户目录下启动并提示，`ui` 先重新授予前台权限，这一步失败也只提示；
- 其他登录会话的进程不计入。

模拟函数会核对收到的进程名、服务名、托盘路径和工作目录，写错名字的改动不会混过测试；终端启动还要带 `-ErrorAction Stop`，因为工作目录无效之类的错误是非终止错误，不加就进不了 `catch`。该提示的情况恰好一条提示，其余情况没有提示。启动托盘的函数也不能向输出流写值，否则 `xq_wintun ui` 等命令会多打印一个 `True` 或 `False`。

唤醒信号用一次性的事件名测试，不会打开本机正在运行的托盘窗口。测试检查以下几点：
- 脚本默认的事件名与托盘源码中的一致（只比对文本，不打开真实事件）；
- 唤醒和 explorer 启动的默认等待时间为 3 秒，与上文一致；
- 唤醒和授予前台权限的函数不向输出流多写值，否则调用方的 `if` 会把失败当成成功；
- 托盘退出后查看一次进程列表就停止等待，超时也有上限；
- 等待期间才建立的事件照样会被触发；
- 无权打开的事件立即按失败处理，不抛出错误，也不等满超时（部分沙箱不执行事件的访问控制，此时这一项输出 `SKIP`）；
- 先授予前台权限，再触发事件；
- 没有事件可触发时，不授予前台权限；
- 触发后不留下事件句柄，托盘退出后事件随之消失。

测试还会为两种启动方式各建一个关闭时结束全部成员进程（`KILL_ON_JOB_CLOSE`）的临时 Job Object，在其中带着 `[TUN]` 环境变量，分别用 `Start-Process` 和桌面 explorer 启动测试程序。测试程序每次运行用不同的进程名，不会把其他测试或其他会话的进程算进来。终端方式要等测试程序写出启动报告，确认它确实在 Job 里运行，再关闭 Job，并等到它被结束。explorer 方式要求函数返回时新进程已经存在，且只返回一个布尔值；函数看不到新进程时（测试把进程查询换成只返回一个原有进程），应返回失败：explorer 启动失败时不会报错，只能靠看到新进程确认启动成功。关闭 Job 后，它应继续运行，并满足以下条件：
- 父进程为 `explorer.exe`；
- 工作目录为用户目录（启动器本身在临时目录运行，这项检查才有意义）；
- 收到的参数与 `--open "a b"` 一致；
- 不带测试设置的环境变量。

当前登录会话里没有 `explorer.exe` 时，这一项会输出 `SKIP`。管理员窗口会直接执行提权命令。依赖 UAC 子进程的两项 `route sync-pf` 篡改检查和卸载提权与本地清理检查会在此时输出 `SKIP` 并说明原因。

```powershell
pwsh.exe -NoProfile -File .\tests\test_win_proxifyre.ps1
```

## 地区会话验证（2026-12-14）

在 PowerShell 7.6.11 下通过本机启动壳分别进入两个 TUN 会话。交互命令读到的 `Culture` 和 `UICulture` 分别为 `en-US`、`zh-SG`。Node.js 和 Python 对 1 月、7 月的洛杉矶偏移分别为 `-08:00`、`-07:00`，新加坡均为 `+08:00`。两次退出后，父窗口都保留了测试前设置的 `TZ=UTC` 和 `zh-CN`。此次检查未测试公网出口。

## 托盘脱离终端验证（2026-12-14）

在本机 PowerShell 7.6.11 下测试。发起命令的终端位于 `[TUN:US]` 会话中，带有 `XQ_WINTUN_ACTIVE=1`、`XQ_WINTUN_REGION=US` 和 `TZ=PST8PDT`。测试把它放进一个关闭时结束全部成员进程、且不允许成员脱离的 Job Object（`KILL_ON_JOB_CLOSE`），在其中执行 `xq_wintun on`，再关闭 Job 来模拟终端关闭。

- 改动前的脚本用 `Start-Process` 启动托盘。命令同样输出 `[OK]`，但 Job 关闭 2 秒后托盘已退出。
- 改动后，在 Job 关闭后第 1、5、10 秒检查，托盘均在运行，父进程为桌面 `explorer.exe`。`ProxiFyreService` 保持 `Running`，已打开的两个 `[TUN]` 会话的启动壳仍在运行。
- 用测试程序代替托盘重复检查：经桌面 explorer 启动的进程以用户目录为工作目录，不带 `XQ_WINTUN_ACTIVE`、`TZ` 和测试设置的变量。它所在的 Job 只设置了 `JOB_OBJECT_LIMIT_BREAKAWAY_OK`，没有 `KILL_ON_JOB_CLOSE`。
- 让 explorer 启动不存在的文件时，explorer 会弹出错误提示，调用要等提示关闭后才返回。因此脚本先确认托盘文件存在，再以完整的磁盘路径交给 explorer 启动。
- 部署前已打开的终端仍在用旧函数，由它启动的托盘父进程是该终端的 `pwsh.exe`。重开终端后，日常使用中启动的托盘父进程为 `explorer.exe`。
- 2026-12-15 补测管理员终端与前台唤醒：在提权管理员 PowerShell 7 中调用 `Start-XqDesktopProcess` 时，新进程由桌面 `explorer.exe` 创建并自动降权为普通非管理员令牌（`IsAdmin=False`）；随后在普通非管理员窗口调用 `Send-XqTrayShowSignal`（先 `AllowSetForegroundWindow` 再触发 `Local\` 命名事件），目标窗口无权限阻碍地收到信号并成功切到系统前台（`ForegroundAcquired=True`）。

## 本机部署与验收记录（2026-12-12）

环境：Windows 11 专业版 x64（Build `26200`）、PowerShell `7.7.0`、`.NET Framework` Release `533509`、VC++ 运行库 `14.44.35211.0`、本机 Karing 监听 `127.0.0.1:3066`；物理网卡 `WLAN` 同时具备私网 IPv4（`192.168.5.0/24`）与公网 IPv6。测试前通过 `-StopProxifier` 退出 `Proxifier.exe` 并停止 `ProxifierDrv`。

1. **安装与状态核对**：
   - `install.ps1 -Check` 全部通过；两个官方 MSI 长度、SHA-256 与 WinpkFilter 数字签名校验通过。
   - 安装后 `NDISRD` 为 `Running [System]`（`ndisrd.sys 3.6.2.1`），`ProxiFyreService` 启动模式为 `Manual`，启动后状态 `Running`。
   - 引擎日志（`C:\Program Files\ProxiFyre\logs\logfile.txt`）无配置警告，记录 `ETW session ProxiFyreProcessTree, Kernel-Process ProcessStart/ProcessStop` 正常启动，且子进程归属命中 `XQ-TUN-RUN.EXE` 的 `includeChildren` 规则。
2. **6 项真机对照验收（`verify.ps1`，`2026-12-12 23:44` 全部 `[PASS]`）**：
   - **宿主普通进程裸 TCP**：返回 `<直连出口 IP>`（不受影响）。
   - **代理会话裸 TCP（`-NoEnv` 清空全部代理环境变量）**：返回 `<代理出口 IP>`（与 `<直连出口 IP>` 不同，证明不靠环境变量由 NDIS 包层透明转发）。
   - **裸 UDP STUN（`-NoEnv` 原生 `SOCK_DGRAM` 访问 `stun.cloudflare.com:3478`）**：宿主普通进程返回 `<直连出口 IP>`；代理会话返回 `<代理出口 IP>`，与代理 TCP 出口完全一致。
   - **公网 IPv6 防泄漏正反对照**：宿主普通进程裸 `AF_INET6` 连接 `[2400:3200::1]:443` 返回 `CONNECTED`（证明宿主公网 IPv6 直连畅通）；代理会话内同一连接返回 `BLOCKED:TimeoutError`，同时引擎日志记录 `Blocking IPv6 TCP traffic for a matched process because the selected proxy does not support IPv6 destinations`。
   - **局域网直连（`bypassLan`）**：在本机 `WLAN` 物理局域网地址随机端口临时监听 TCP，代理会话 `-NoEnv` 下连接返回 `LAN_DIRECT_OK`。
   - **多级子进程树继承**：`xq-tun-run.exe -> pwsh.exe -> cmd.exe -> python.exe`（`-NoEnv`）三级派生下裸 TCP 出口仍为 `<代理出口 IP>`。
3. **后台启动与托盘 UI 验证（同日补充）**：
   - **`xq_wintun start -NoEnv`**：含空格路径下后台启动测试脚本，约 130 ms 立即返回终端，子进程裸 HTTPS 出口为 `<代理出口 IP>`（`XQ_WINTUN_ACTIVE=1`），子进程结束后后台隐藏的 `xq-tun-run.exe` 自动退出（残留进程数 `0`）。
   - **右下角状态托盘与配置引擎**：验证单实例互斥保护（重复调用保持单进程）、`ProbeSocks5AndEgress` 探测 `127.0.0.1:3066` 返回 `TCP=True, UDP=True` 与 `<代理出口 IP>`、添加带空格路径 `Code.exe` 与切换端口 JSON 二次校验通过、同步更新 `xq_common.ps1` 保持 `UTF-8 with BOM`（该同步功能已于 2026-12-14 移除）。

4. **状态诚实性与异常边界补测（2026-12-15）**：
   - **会话中途强杀 `ProxiFyreService`**：在存在活跃 `xq-tun-run.exe` 且持有已连通代理 TCP 连接时强杀 `ProxiFyre.exe`（`Stop-Process -Force`），服务变为 `Stopped`（MSI 默认未设 SCM 崩溃自启），原有代理 TCP 连接发包报错断开（`SocketException`，不静默转直连）；跨越 4.4 秒（>2 个轮询周期）后托盘进程全程留驻未退出，服务恢复启动后同一托盘自动恢复正常态。
   - **管理员终端降权启动与跨窗口切前台**：提权管理员窗口经桌面 `explorer.exe` 拉起的进程实测 `IsAdmin=False`，普通窗口触发唤醒事件实测 `SignaledByNonAdmin=True`、`ForegroundAcquired=True`。
   - **DNS 污染双态对照**：`-NoEnv` 代理会话内直连不可达测试公网 IP `198.51.100.1:443` 并发送 `TLS SNI = icanhazip.com`，经本机 Karing `127.0.0.1:3066` 嗅探修正后实测返回 `HTTP/1.1 200 OK`；而目标为回环 `127.0.0.1:1` 时直接在本地拒绝（`SocketException`），包不送达 Karing。

5. **多路可调端口路由与全盘安全加固真机验收（2026-12-16）**：
   - **环境切换与安全加固**：已由 Clash Verge Rev `2.6.0`（Mihomo Meta `v1.19.35`）全面接管 `7897`（规则分流）、`3066`（仅本机全局）、`4066`（局域网/WSL 全局）及 `0.0.0.0:17001..17007`（7 个中文国家策略组，首位均为 `REJECT` 防回落直连），并配合 `v2rayN` 本地混合端口 `127.0.0.1:16880`。`lan-allowed-ips` 将 TCP 来源限制在回环和可信局域网/WSL 网段。模板使用 `log-level: warning`，Clash Verge 的「日志等级」可覆盖模板，复核时运行值为 `info`。在 `rules` 首条实测经局域网 IP 访问 `7897` 跳转至 `127.0.0.1` / `localhost` 均被 `REJECT` 拦截。
   - **监听端口复测（2026-12-17）**：Mihomo `v1.19.35` 在主端口和槽位端口均拒绝白名单外的 TCP 连接。同一来源无需认证或先发起 `UDP ASSOCIATE`，直接发送到同端口的 SOCKS5 UDP DNS 查询仍能收到应答。
   - **规则端口复测（2026-12-17）**：在私有 Mihomo `v1.19.35` 实例上，用模板的嗅探配置和前导规则、以局域网地址为来源复测。目标为 `127.0.0.1`、`localhost`、`::ffff:127.0.0.1`、`0.0.0.0` 时均被首条规则拒绝。访问域名时，规则匹配不再触发本机 DNS 查询（改动前会触发）。以 IP 访问私网地址按直连规则放行（改动前被拒绝）。解析到 `127.0.0.1` 且命中直连规则的域名可以连到回环服务，目标被嗅探改写为这类域名时相同。
   - **槽位同步与原规则保护**：执行 `xq_wintun route sync-pf`（1 次 UAC，`-EncodedCommand` + 双 SHA-256 哈希锚定）将 8 个预留槽位合并写入 `app-config.json`（共 9 条规则），实测原 `proxies[0]` 仍完整保留 `127.0.0.1:3066`、主启动壳与用户自加的 `ms-teams.exe`，`excludes` 当时自动补齐 `verge-mihomo.exe`/`mihomo.exe`/`clash-verge.exe`（现版本同步时还会补齐 `verge-mihomo-alpha.exe`），`xq_wintun route list` 显示 8 / 8 槽位全部 `PF同步 = OK`。
   - **7 国全覆盖透明出口对照（`-NoEnv` 清空全部代理环境变量）**：经 `override-expr` 为全部 VLESS + REALITY 节点注入 `reality-opts.support-x25519mlkem768: true` 后，在线节点由 `10/17` 提升至 `15/17`；逐一通过 `xq_wintun run -Route <别名> -NoEnv curl.exe -4 -s https://api.country.is/` 实测全部 7 个国家端口均准确匹配对应国家出站（`us→US`、`sg→SG`、`jp→JP`、`hk→HK`、`de→DE`、`uk→GB`、`kr→KR`），且 `v2rayn` 走独立 16880 通道互不干扰。
   - **免 UAC 实时热切换、端到端自检与槽位嵌套实测**：`xq_wintun route ping all`、`route ping <节点|别名>` 及 `route ping v2rayn`（直测 `127.0.0.1:16880` 混合端口握手耗时 `2 ms`）均通过；`xq_wintun route set us <节点>` 耗时 `22 ms`（0 UAC，`ProxiFyreService` PID 全程未变）。普通权限 `xq_wintun status -Verify` 在普通窗口与 `[TUN:jp]` 槽位会话内均返回 `PASS`（公网 IP 自动脱敏），且在 `[TUN:jp]` 会话内执行不带 `-Route` 的 `xq_wintun run` 稳定保持 `JP` 出口不漂移回 `3066`。托盘配置窗口浅/深色第 0/4 页实景渲染无溢出。

未覆盖项（尚未在本次验收中实测）：

- `ProxiFyreService` 运行期间与本机内核反作弊游戏（如 WeGame/LOL、Steam EAC 游戏）同开兼容性。

记录中的 `<直连出口 IP>` 与 `<代理出口 IP>` 为实测公网地址的脱敏占位符，无需填写。时区、语言和代理设置不会改变实际所在地，也不保证第三方账号的地区资格或风控结果。服务使用地区应以提供方的规则和真实使用情况为准。
