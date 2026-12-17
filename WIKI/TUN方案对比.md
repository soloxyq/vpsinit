# 五套代理与 TUN 方案对比

整理日期：2026-11-30，2026-12-03 第二轮：按现行代码重新通读三套（WSL 为 2026-11-28 修订 `54c83b0`），每套由一个代理提改进，再由另一个代理逐条反驳；2026-12-07 第三轮：审查 2026-12-03 以来 codex 的 9 个提交（`c88f87f..456b1a4`），再为 Docker 提借鉴、逐条反驳，结果是 Docker 的 C 批和两份迁移清单里的新条目（见文末「2026-12-07 审查记录」）；2026-12-09：Docker 的 B 批（`iptables-legacy` 出站与转发过滤链、核心专用 UID 990）与 `rebuild.sh` 在本机完成重建部署并验收；2026-12-11：WSL 及 VPS 镜像代码更新到修订 G，WSL 控制器为 `704305c42dcc`；2026-12-12：新增两套 Windows 11 原生方案——[Windows PowerShell 窗口级代理](WIN_PROXY/README.md)（零驱动环境变量方案）与 [Windows 单会话透明代理（ProxiFyre）](WIN_PROXIFYRE/README.md)（NDIS LWF + ETW 进程树包级透明 TCP/UDP 转发方案），均已在本机 Windows 11 实测验收；2026-12-15：WIN_PROXIFYRE 补齐配置未重载门禁、服务意外停摆托盘留驻告警、PowerShell Tab 补全、现代化配置 UI 及跨权限唤醒/强杀服务/DNS 污染双态真机实测；2026-12-16：WIN_PROXIFYRE 扩展基于 Clash Verge Rev（Mihomo Meta）+ v2rayN 的多路可调端口路由（预留 7 国中文策略组 + v2rayN 共 8 槽位独立启动壳副本 + Named Pipe/HTTP 控制面免 UAC 毫秒级热切换 + 托盘第 5 页与右键路由菜单，离线回归扩至 66 项 PASS 并完成 7 国全覆盖出站与 22ms 热切验收）。Linux TUN 部分对象是 [Docker TUN](DOCKER_TUN/README.md)、[WSL 全流量代理](WSL_TUN/README.md) 和 [VPS 用户级 TUN](VPS_TUN/README.md)（便携包 `scripts/xq-user-tun`）。历史方案 `VPS_TUN/scripts/xq-tun`、`xq-user-proxy` 只作参考。结论来自通读代码、测试和文档；第二轮时只有 Docker 方案在本机运行。2026-12-03 起 WSL 方案也已安装在一台 WSL 机器上（见文末“WSL 机器上的印证记录”），VPS 方案没有在这里执行过。

## 选哪一套

- **Docker TUN**：一整个开发环境都要走代理，环境可以放进容器。隔离靠容器自己的网络命名空间，宿主不受影响，普通公网 UDP 也走代理。公网客户端连不进容器，要先登录宿主，或走地址在直连网段内的局域网或 VPN。
- **WSL 全局**：WSL 里的一切都走 Windows 上的 Karing，需要随时开关，重启后默认关闭。
- **VPS 单用户**：多人共用的宿主机，只让一个账号走代理，root、sshd 和其他账号不变。
- **Windows 窗口代理（非 TUN）**：在 Windows 11 本机 PowerShell 7.3+ 里只让当前终端窗口认环境变量的子程序走本地 Karing 代理，零内核驱动、不动全局设置，新开窗口默认关闭；不接管不认环境变量的程序与普通 UDP，无防直连。
- **Windows 单会话透明代理（ProxiFyre）**：在 Windows 11 原生（不经 WSL、不建 Wintun 虚拟网卡、不改系统路由）只让 `xq_wintun shell`/`run` 启动的驻留壳 `xq-tun-run.exe`（或按槽位隔离的 `xq-tun-run-<port>.exe`）及其 256 层子孙进程透明走本机 Clash Verge Rev（或 Karing / v2rayN）SOCKS5（覆盖不认环境变量的裸 TCP + 裸 UDP/QUIC，并阻断匹配进程的 IPv6 防泄漏），同时保持宿主微信、国内软件和游戏在物理网卡原生直连。

## 对比

| | Docker TUN | WSL 全局 | VPS 单用户 | Windows 窗口代理（非 TUN） | Windows 单会话透明代理（ProxiFyre） |
| --- | --- | --- | --- | --- | --- |
| 接管谁 | 容器内所有用户 | 发行版主网络命名空间内除核心专用账号外的所有用户；容器和其他命名空间不经 TUN。WSL 虚拟机里的其他发行版共用这个命名空间，也会被接管（未验证）；与核心 UID 号相同的进程按核心对待 | 宿主上一个 UID 的全部会话 | 当前 PowerShell 窗口及其后续启动的子进程（仅限读取代理环境变量的程序）；其他窗口和桌面程序不受影响 | 驻留启动壳 `xq-tun-run.exe`（或按 `-Route`/`-Port` 隔离的槽位启动壳 `routes\xq-tun-run-<port>.exe`）及其 ETW 追踪的子孙进程树（最深 256 层）；支持多窗口并行走不同上游端口；普通窗口、微信、游戏和脱离该进程树的外部服务不受影响 |
| 怎样选流量 | `ip rule` 110，无选择器，查表 `2022` | `ip rule` 18402，`iif lo`（本机发出的流量），查表 `20260`；端口 53 先由 18388/18389 处理 | nft 按 socket UID 和目标用户连接的 ct mark 打 fwmark（内核代发的 RST、ICMP 跟随所属连接），规则 18410 查表 `20261` | 进程环境变量（`HTTP_PROXY`、`HTTPS_PROXY`、`ALL_PROXY`、`NO_PROXY`），不改路由或防火墙 | `WinpkFilter`（`ndisrd.sys` NDIS LWF）包级拦截 + `ProxiFyreProcessTree` ETW 进程树匹配，不建虚拟网卡、不改系统路由表 |
| 核心怎样不绕回自己 | 按目的地址：私网段（100–104）查主表；上游在直连段之外时再加上游 `/32`（99），本机上游在直连段内，没有 99 | 按身份：核心 UID（18401）查主表 | 核心是 root，本来就不被选中 | 无独立核心；上游客户端（Karing）由 Windows 独立运行，不继承当前窗口环境变量 | 仅匹配 `xq-tun-run*.exe` 进程树，且 `excludes` 显式排除 `karingService.exe`/`karing.exe`/`verge-mihomo.exe`/`mihomo.exe`/`clash-verge.exe`/`xray.exe`/`v2rayN.exe` |
| 防直连 | 两层（2026-12-09 B 批起）：表内 `unreachable` 常驻，加 `iptables-legacy` 的 `OUTPUT`（`docker-tun-egress`）与 `FORWARD`（`docker-tun-forward`）默认丢弃（实测强绑 `eth0` 的 UDP 立即返回 `EPERM`、不发 ARP）。此前只靠路由一层与网桥无人代答 ARP（2026-12-03 实测） | 两层：表内黑洞常驻，加 nft `output` 默认丢弃 | nft 守卫丢弃；表内黑洞要靠 nft 打标才走得到 | **无**；不认环境变量的程序（如 PS 5.1 `Invoke-WebRequest`、旧版 Node、硬编码直连工具）直接直连，不阻断 | 上游断开而服务在运行时，匹配流量连接失败、不回退直连（国家策略组首位固定 `REJECT`）；`shell`/`run`/`start` 启动前门禁校验服务、配置未重载（Stale Config）与上游握手，支持普通权限 `status -Verify` 端到端比对检测 ETW/规则失效；**无服务崩溃防火墙兜底**（WFP 在 NDIS 之前，不能叠加防火墙出站封锁；实测强杀服务时已有代理连接断开不转直连，新建连接不再接管，有存活会话时托盘留驻弹告警气泡；TCP 空闲 ~5 分钟会断开、ICMP 不走代理） |
| nft 规则集被清空 | 不受影响，没有用 nft | 未绑定网卡的公网连接，核心在时仍进 TUN，核心停后止于黑洞；发往非本地解析器的 53 端口经 18388/18389 仍进 TUN 或黑洞；发往 WSL 本地 resolver 的 DNS 直连；绑定网卡的程序可直达同网段主机；核心 UID 可直达任意地址 | 目标用户的新连接和 DNS 直连，直到执行 `xq_proxyon` 重建；`xq_proxystatus` 只能发现，没有定时检查 | 不适用（Windows，无 nft 与内核路由改动） | 不适用（Windows NDIS LWF 驱动层） |
| 局域网 | 私网段直连 | 私网段直连（2026-11-28 起，此前全部交给 Karing），端口 53 除外 | 私网段直连 | 靠 `NO_PROXY`（回环与三段 RFC 1918 私网 CIDR），由各客户端自行解析 | `bypassLan: true`（`10/8`、`172.16/12`、`192.168/16`、`169.254/16`、`224/4` 及本地 IPv6 包层直连，已实测） |
| 从外面连进来 | 局域网和宿主可以；公网客户端不通：入站包在反向路径校验处被丢弃（`rp_filter=1`，选路查询已证实），放宽后回复也会进 TUN | localhost 转发可用；Windows 发起的访问 2026-11-29 实测可用；直连段以外的对端，回包进 TUN | 系统 sshd 不受影响（推断，未实测）；目标用户自己的服务，公网客户端不通，局域网可以 | 不受影响（不改动主机网络栈或路由） | 不受影响；MSI 仅对 `ProxiFyre.exe` 本身加两条本地重定向监听的入站放行规则 |
| DNS | 公网 DNS 原样进 TUN，核心接管后走 DoH；不改写、无映射要清 | DNAT 到 `127.0.0.1:40`，独立 conntrack zone | 本机地址的查询 DNAT 到 `127.0.0.1:40`，公网 DNS 原样进 TUN | 不拦截系统 DNS；经 HTTP 代理的域名一般由代理端解析，直连或自行本地解析的程序走 Windows 系统 DNS | 默认 `dns.mode: Direct`（免劫持全机 `Dnscache` 影响微信/游戏 CDN；代价是会话内 53 端口 DNS 明文直连，数据流仍走代理）；实测假公网 IP 污染可由上游 TLS SNI 嗅探修正，污染为回环/私网或 `NXDOMAIN` 时需客户端显式代理参数 |
| 公网 UDP | 经 SOCKS5 UDP | 经 SOCKS5 UDP | 经 SOCKS5 UDP（2026-12-10 起；此前进 TUN 后由核心的规则拒绝），核心停止时进黑洞 | 不接管（HTTP 环境变量代理不覆盖普通 UDP；仅显式支持 `ALL_PROXY`/SOCKS5 的少数工具例外） | **经 SOCKS5 `UDP ASSOCIATE`**（`-NoEnv` 下裸 UDP STUN 已实测与代理 TCP 同出口） |
| IPv6 | 在容器内禁用 | 公网 IPv6 由规则和 nft 阻断；私网、链路本地、多播直连（2026-11-28 起） | 只对目标用户阻断公网 IPv6；ULA、链路本地、多播直连 | 不阻断，沿用 Windows 原有网络配置；直连程序可照常使用 IPv6 | 宿主普通进程公网 IPv6 照常直连；**代理进程树内公网 IPv6 被 ProxiFyre 直接阻断**（`supportedAddressFamilies: ["IPv4"]`，已做正反对照实测） |
| 核心退出 | 一律原地重启，间隔从 2 秒加倍到 30 秒，会话不断；期间公网被拒。只按进程是否存在判断，卡住的核心不会被重启（C 批起完整诊断会提示）。sshd 退出或配置写坏同样不结束容器（2026-12-03 起） | 任何退出都由 systemd 重启（`Restart=always`，2 秒起退避到 60 秒，不限次数，修订 A 起）；关闭先删标记，不会再起；期间公网被拒。开启失败后自动重启的核心会挂上路由，但不算开启完成，`status` 返回 1 | `Restart=always`，间隔 2 秒，60 秒内 5 次后停住（2026-12-06 起）；每次重启都要通过 `prepare` 和 `attach` | 上游 Karing 退出或不可达时，走代理的程序连接失败；不认环境变量的程序仍直连 | `ProxiFyreService` 停止后不再接管新连接，应用仍可能使用显式代理；非预期停摆且仍有 `[TUN]` 会话时，托盘经 2s 防抖后留驻切换琥珀图标并弹原生告警气泡（主动 `xq_wintun off` 则经命名事件通知托盘安静收起）。服务未运行时 `xq_wintun shell/run/start` 拒绝启动 |
| 开关和状态 | 没有开关，停容器就是关；`HEALTHCHECK` 每 60 秒做一次本机检查（只报告），另有核心加载记录；C 批（2026-12-07 部署）加核心状态记录 `/run/docker-tun.state`（只供诊断读） | ON/OFF 控制器、状态文件、锁 | ON/OFF 控制器、状态文件、锁 | `xq_setproxy`/`xq_unsetproxy`（纯代理）与 `xq_proxyon`/`xq_proxyoff`（加 `TZ=PST8PDT`、线程语言 `en-US` 及原样还原）；无持久状态文件 | `xq_wintun on`/`off`/`status [-Verify]`/`ui`/`route`/`shell`/`run`/`start`（含动态 Tab 自动补全与多路免 UAC 节点热切换）+ 右下角状态托盘与 5 页配置 UI（全提权异步互斥、`-EncodedCommand` 零 `.ps1` 落盘与双 SHA-256 防并发覆盖）；免提权核对驱动、服务、Session 0 启动时刻、端到端公网出口比对、出口国家与多路槽位同步状态；路由元数据存 `%LOCALAPPDATA%\xq-wintun\routes.json` |
| 重启之后 | 自动开启 | 默认 OFF | 默认 OFF | 默认 OFF（新开窗口默认关闭） | 默认 OFF（`ProxiFyreService` 为 `Manual`） |
| 已部署机器的升级 | `upgrade.sh` 原地换文件，失败自动放回；`rebuild.sh` 重建镜像并换容器，新容器验收不过自动换回（2026-12-09 已在宿主机完成预检与正式重建；中断与 `--rollback` 仍为离线验证） | `upgrade.py`，失败自动恢复，可续作 | 没有工具，手工替换 | 手工替换共享脚本 `xq_common.ps1` 或对应 `$PROFILE`，执行 `. $PROFILE` 重载 | 更新 `install.ps1` 中的 MSI 文件名和下载地址、`install-admin.ps1` 中的版本号，以及两处的字节数和 SHA-256，再重跑 `install.ps1`（MSI 支持同架构原地 major upgrade），或用 `uninstall.ps1` 一键卸载回退 |
| 真实内核测试 | `docker-cycle.sh`，完整容器；C 批（2026-12-07）与 B 批（2026-12-09，含 UID 990、`OUTPUT`/`FORWARD` 跳转缺失诊断与恢复）均已在宿主机跑通；新容器内已实测普通用户强绑 `eth0` 的包级 `DROP` 与 `EPERM`，卸链反例与 TCP 超时留待独占测试网络 | `netns-check.py`（替身核心和 Karing），`tests/test_upgrade.py --netns`（真实 ip、nft、conntrack） | 已部署版本在 2026-12-06 以 root 完成三身份与 12 项真实核心验收；当前便携包控制器为 `4bd101f2d7cb`，2026-12-10 的 `core-check.py` 已为 13 项，新增核心信任链检查，尚未重新部署真机 | 无内核改动；2026-12-12 已在本机 Win11 实测 PS 7.7.0、PS 5.1、原生 `curl.exe`、Node 22.24.0 闭环代理及 `TZ=PST8PDT`（含夏令时边界） | 2026-12-12 在本机 Win11 跑通 `verify.ps1` 全部 6 项真机正反对照（宿主直连、`-NoEnv` 裸 TCP、裸 UDP STUN、公网 IPv6 直连 vs 会话阻断、物理局域网 `bypassLan`、三级子进程树继承）；2026-12-14/15 实测地区会话、桌面脱离 `KILL_ON_JOB_CLOSE`、UAC 中断恢复、管理员降权启动与跨窗口切前台、强杀服务表现及 DNS 污染双态对照；2026-12-16 实测 8 槽位 `sync-pf`、`-NoEnv` 下 7 国端口全覆盖独立透明出站（`US/SG/JP/HK/DE/GB/KR`）及 `22ms` 免 UAC 热切节点（`ProxiFyreService` 零重启，离线回归 66 项 PASS） |
| 代码规模 | 容器内约 1770 行，另有宿主安装、升级、重建脚本约 1760 行（不含测试，B 批后） | 控制器约 3500 行，另有安装、升级工具 | 控制器约 1400 行，另有安装器 | 共享脚本约 330 行（含 `xq_codex_update`，面向 PS 7.3+），PS 7 入口 25 行 | 启动壳 C# 约 125 行，状态托盘与 5 页配置 UI C# 约 7,900 行，控制与安装/卸载脚本约 2,900 行，Mihomo 多端口模板约 175 行，真机验收脚本约 295 行（另有离线测试约 3,050 行） |

## 各自的长处

- **Docker**：防直连不依赖 nft；没有需要恢复的状态（C 批的 `/run/docker-tun.state` 只供诊断读），每次启动由内核现状推出还差哪些命令，从任何一步中断都能收敛；例外按目的地址而不是身份，核心自己也受约束；`unreachable` 让程序立刻得到“没有路由”，不用等超时；安装以完整验收作为提交点。
- **WSL**：开启之前先与上游握手、让核心校验配置，不通过就不动网络；已经开启时反过来，先恢复防直连再做检查；原地升级登记每个已发布版本，失败、信号、断电都有出路；文档把“宿主上观察过”“只有测试”“没有验证”分开写。
- **VPS**：对核心加载的配置留有记录，改了文件没重启会如实报告；每一步都注入“失败”和“生效后中断”，再证明重复关闭能清理干净；真实核心的测试带反例对照；`xq_proxystatus` 逐个说明默认 DNS 的实际路径。
- **Windows 窗口代理**：零系统侵入、零内核依赖，仅面向 PowerShell 7，通过 `xq_common.ps1` 单点维护代理开关、时区/语言还原与 Codex 更新；定位是轻量级按窗口协作代理。
- **Windows 单会话透明代理（ProxiFyre）**：在 Windows 11 宿主机不建 Wintun、不改系统路由表的前提下，实现了对单终端进程树的包级透明 TCP + UDP 转发与公网 IPv6 阻断防漏，同时让微信和游戏保持 100% 物理网卡直连；代价是依赖第三方签名 NDIS 驱动且无服务崩溃时的防火墙级硬防直连。

第二轮（2026-12-03）的整体判断：三套都已是各自用途下合适的设计，没有找到保证不变而明显更简单的方案。
- **Docker**：路由层设计是三套里最好的。当时剩下的缺口在路由层之下（绑定网卡、核心以 uid 0 运行），加路由规则补不了（2026-12-09 B 批已补上，见下）。
- **WSL**：复杂度来自四个事实：解析器是本地地址，只能靠 nft 改写；绑定网卡的程序能绕过路由，必须有 nft；虚拟机的命名空间由所有发行版共享；默认关闭，需要状态和清理。Docker 四样都没有，所以不能照搬它的简单。
- **VPS**：配置、归属记录、故障注入是三套里最严的。唯一的结构性缺口是一张 nft 表同时承担选流量、防直连和 DNS。

## 已经互相学到的

### Docker

| 学到的 | 来自 | 落在哪里 |
| --- | --- | --- |
| 核对整套规则和防直连路由，而不只看选路。此前删掉防直连路由或多出一条规则，状态仍是全部通过 | VPS、WSL | [policy.py](DOCKER_TUN/policy.py) `audit`，`docker-tun-status` |
| 核心退出后原地重启，每次启动前先补回保护；核心起不来、配置写坏也能 SSH 登录修，只有保护本身装不上才停容器。此前核心一崩溃，容器和全部会话一起结束 | VPS、WSL | [entrypoint.sh](DOCKER_TUN/entrypoint.sh) |
| 核心以专用账号 `docker-tun-core`（UID/GID 990）运行，设置 `no_new_privs`，B 批后原地升级将核心能力收窄到 `NET_ADMIN` | VPS、WSL | entrypoint.sh |
| 检查配置的含义：拒绝 `auto_route`、不经代理的 DNS、缺少 53 端口接管 | VPS | [config.py](DOCKER_TUN/config.py) |
| 记录核心加载的配置，改了没重启就报异常；`--fingerprint` 核对版本 | VPS、WSL | entrypoint.sh、[status.py](DOCKER_TUN/status.py) |
| 上游握手探测、普通 UDP 的 STUN 探测、不经代理的 DNS 给出警告、运行中复查 IPv6 | WSL、VPS | status.py |
| 原地升级：先在隔离容器里测新文件，再备份、替换、验收；不通过、被中断或终端断开都自动放回，可 `--rollback` | WSL | [upgrade.sh](DOCKER_TUN/upgrade.sh) |
| 以 root 运行的文件必须只有 root 能改写 | WSL、VPS | status.py、upgrade.sh |
| 不联网的本机检查供 `HEALTHCHECK` 使用；`install.sh --check` | VPS、WSL | status.py、[Dockerfile](DOCKER_TUN/Dockerfile) |
| 直连网段只写一份；断言要有会失败的对照；任意一步中断后重跑必须补全；升级的每一步都注入失败和中断 | VPS、WSL | policy.py、[tests/](DOCKER_TUN/tests/) |

第二轮（2026-12-03，A 批）。离线测试全部通过，新逻辑逐处改坏 38 种都有测试失败，独立审查和复核的发现已修正；2026-12-03 已用 `upgrade.sh` 部署到本机容器并通过验收：

| 学到的 | 来自 | 落在哪里 |
| --- | --- | --- |
| 配置白名单：核心只能有那一个 SOCKS5 出站，不能有 `endpoints`，规则不能指向别的出站，任何位置都不能绑定网卡（`bind_interface`、`default_interface`、`auto_detect_interface`），DNS 服务器不能为空，必须保留 ICMP 拒绝规则。此前带 `direct` 出站或 `bind_interface: eth0` 的配置两道检查都放行 | VPS 的 `check_config` | config.py |
| 部署文件不经符号链接，配置所在目录也只许 root 改写 | WSL 的 `unsafe()` | status.py「部署文件」 |
| 核心加载记录加上二进制摘要，二进制被换而核心没重启会报异常 | VPS、WSL 的核心启动记录 | entrypoint.sh、status.py「核心配置」 |
| sshd 像核心一样原地监管：配置写坏或 sshd 退出不再结束容器，约每 10 秒重试，修好自动开放；「SSH 服务」读内核套接字表核对 22 端口由 root 监听，不连 22（sshd 会把每次连接写进日志） | 仿 WSL、VPS 由 systemd 监管服务 | entrypoint.sh、status.py |

同时修掉的问题：README 里升级、替换、回滚三段命令各有缺陷（按安装器部署的机器上基础镜像标签不存在；重建会把上游改回模板地址；`:checked` 在测试之前就打上；停了旧容器才发现改名冲突；回滚后 Docker 服务或宿主一重启，两个容器会抢同一端口），都已重写。实现原地重启时先试了 bash 的 `wait -n`，发现 bash 5.1 会漏掉调用之前已被信号杀死的作业，于是改为轮询。

第三轮（2026-12-07，C 批）。每条由一个代理对照 WSL、VPS 的现行代码提出，另一个代理反驳后删减。容器里的部分都用 `upgrade.sh` 带进了现有容器：2026-12-07 宿主机上的 `--check` 和正式升级各跑一遍新的 `docker-cycle.sh`，都通过，升级后的诊断全部 `[PASS]`；验证见 [README 的验收记录](DOCKER_TUN/README.md#验收记录)：

| 学到的 | 来自 | 落在哪里 |
| --- | --- | --- |
| 诊断直接问上游要核心最先需要的东西：握手、`CONNECT` 到核心的 DoH 服务器、按配置的名称校验证书、一次 DoH 查询，共用一个期限，失败时说出是哪一步（连不上、拒绝代理、TLS 或证书、DoH）；遇到自定义 DoH 参数（如 `headers`、自定义 CA）或 `dns.rules` 时报告实测端点并降为 `[WARN]`。只在到上游的路由正确时探测，不经可能出问题的核心。只有在能确认同端点同参数（`[PASS]`）而经核心的 DNS 失败时，才提示问题在核心、怎样让入口重启它 | WSL 的 `DOH_PROBE`，VPS 的 `check_upstream` | status.py「SOCKS5 上游转发」，替换只看握手的旧检查 |
| 公网路由失败时分清被拒（`No route to host`，不会直连）和直连（说出从哪个网卡出去） | VPS 的 `path_fault`，WSL 把“不符”和“无法核实”分开 | status.py |
| 入口把核心每次启动的结果写进 `/run/docker-tun.state`：在运行（PID 和启动时刻）、正在启动、没有运行（哪一步失败、连续第几次、何时再启动）。诊断据此核对进程还在、命令行和权限没变；核心不在时不再为加载记录作保 | WSL 的启动记录和 `core_unit_state`，VPS 只在核心运行时读记录 | entrypoint.sh、status.py「核心进程」 |
| 每次启动只读一次配置：`config.py` 校验过的字节经 `mkstemp` 以 `0600` 写成 `/run/docker-tun.json`，策略、`sing-box check`、加载记录和核心都用这一份。核心从标准输入读它，`SIGHUP` 让核心重读时只会失败并照常运行，不会重建 TUN 而丢掉表 `2022` 的路由 | WSL `prepare` 的单次读取，VPS 的 `mkstemp` 私有写入 | config.py `--copy-to`、entrypoint.sh |
| TUN 入站的 TCP 53 和 UDP 53 必须排在其他转发/拒绝规则之前无条件命中 `hijack-dns`，且由 `port` 写明 53（此前限定 `network: tcp` 也能过校验，UDP 53 会不经 DoH 直走 SOCKS；缺省 `port` 会连普通流量一起接管，见 2026-12-07 第三轮复核）；任何 `hijack-dns` 之前不能有改写端口的 `route-options`，TUN 的 `dns_mode` 只能是 `disabled`，配置里的键必须是小写 ASCII 且同一对象里不重复（核心读键不分大小写、会合并重复的对象，同见第三轮复核），`docker-cycle.sh` 实测两种查询均由核心接管；ICMP 拒绝规则必须不带其他条件、`method` 不是 `reply`，并排在任何可能接走 ICMP 的规则之前，`docker-cycle.sh` 断言公网回显没有应答，并以去掉拒绝规则的同一核心作对照 | VPS 的 DNS 规则校验与 `core-check.py`，WSL 修订 A 的 ICMP 实测 | config.py、tests/docker-cycle.sh |
| `--udp` 把 STUN 域名解析与收发纳入同一个单调时钟期限，并另向 HTTPS 要一次出口地址与 STUN 看到的比较 | WSL `check-udp.py`、`host-accept.py` | status.py |
| 主机密钥和 `/run/sshd` 归入 sshd 的监管：补建默认密钥报错记录去重后仍由 `sshd -t` 判断现有密钥是否够用，不会挡住已预置有效密钥的只读环境 | A 批“服务原地监管”的原则 | entrypoint.sh |
| 重启策略不是 `always` 时提醒并给出恢复命令；不接受 `.partial` 备份作 `--rollback`；显式 `--check` 在四个部署文件已相同时仍运行隔离循环测试 | WSL 检查开机复位单元，`upgrade.py` 只放回完整备份 | upgrade.sh |

第四轮（2026-12-09，B 批与镜像重建工具）。2026-12-09 在宿主机完成准备、`rebuild.sh --check` 与正式重建交接（`:checked` 指向 `1cd53ebeadbe`），新容器内 root 读表、`--udp` 转发与普通用户强绑 `eth0` 包级 `DROP` 实测全部通过：

| 学到的 | 来自 | 落在哪里 |
| --- | --- | --- |
| `iptables-legacy` 第二层过滤：`OUTPUT` 首条跳 `docker-tun-egress`（只放行 `lo`、TUN、直连段与上游 `/32`，其余 `DROP`，堵住强绑网卡的同链路回退），`FORWARD` 首条跳 `docker-tun-forward`（全部 `DROP`）；装不上只报告、不挡核心启动；root 诊断核对两条链 | WSL、VPS 的 nft 守卫 | policy.py、status.py「出站过滤」 |
| 核心改用专用账号 `docker-tun-core`（UID、GID 990，无附加组），关掉入口的空转管道描述符；`config.py` 拒绝写日志文件与缓存文件；安装前与失败诊断核对 `/dev/net/tun` 对 990 的读写位 | WSL 的核心专用账号 | entrypoint.sh、config.py、status.py、install.sh |
| 一条命令从运行中容器快照重建镜像、隔离测试并先验收再交接替换容器，失败或中断自动换回，支持 `--rollback` | WSL `upgrade.py` 的状态可恢复升级与回滚 | [rebuild.sh](DOCKER_TUN/rebuild.sh) |

### VPS

- 从关闭状态开启时，先用 `sing-box check` 核对配置、与上游做 SOCKS5 握手，不通过就拒绝，网络保持直连（来自 WSL）。
- `check` 按内核改道时的依据（包的源地址和标记）问公网包实际往哪里走（来自 Docker）。此前有别的策略规则或路由先命中时，用户已被阻断，状态仍报“完整”。
- 测试核对 `dist/` 的部署包就是由当前文件打的（来自 WSL 的校验清单）。
- 修正三处：没有 `/etc/resolv.conf` 时无法开启；`on` 丢掉了它最后打印的状态的返回码；控制器开头的说明与规则不符。

规则文本逐字节不变。细节和当时没有验证的部分见[验证记录的 2026-11-30 一节](VPS_TUN/VPS-用户级TUN一键部署-验证记录.md#2026-11-30-开启前的握手和实际选路)。

2026-12-06（已部署到 Mico-system）：从关闭状态开启前经上游 `CONNECT 1.1.1.1:443` 并完成 `cloudflare-dns.com` 的 TLS（来自 Docker、WSL）；核心单元 `Restart=always`（来自 Docker）；`run()` 超时转为普通失败、核心启动记录加二进制摘要（来自 WSL、Docker）；`xq_proxyon` 出口查询失败返回 3；`status --quick` 和状态里的控制器指纹（来自 WSL）。见[验证记录的 2026-12-06 一节](VPS_TUN/VPS-用户级TUN一键部署-验证记录.md#2026-12-06-开启前的转发探测核心二进制记录与快速状态)。

2026-12-10（同日 03:04 部署到 Mico-system）：目标用户的普通公网 UDP 经上游的 SOCKS5 UDP 转发（来自 Docker、WSL：出站不限 `network`，拒绝规则只留 `icmp`）。规则文本逐字节不变。见[验证记录的 2026-12-10 一节](VPS_TUN/VPS-用户级TUN一键部署-验证记录.md#2026-12-10-版普通-udp-经上游转发)。

### WSL

修订 A（2026-12-04）和修订 B（2026-12-05）已在 WSL 机器上实现并部署，见文末「WSL 机器上的印证记录」的这两节。借鉴的主要有：核心配置补上 ICMP 拒绝（来自 Docker、VPS）；干净开启前经 Karing 做握手、`CONNECT`、TLS、DoH 的全链路探测（来自 Docker、VPS）；`status` 问内核实际选路、检查部署文件（来自 Docker、VPS）；修复式开启先校验再写配置、`prepare` 单次读取并核对配置内容（来自 VPS）；核心单元 `Restart=always` 加退避（来自 Docker）；`status --local`、`--fingerprint`（来自 Docker）。四个受管文件的哈希登记在 `SHA256SUMS`、`upgrade.py` 的发布表和 VPS_TUN 的镜像里，改一个字节就是一次新修订，所以下面清单里的条目仍要攒起来一次做。

## 有意不搬

- **按 UID 选流量、DNS 改写、ON/OFF 控制器** 不进 Docker：容器里没有第二类用户要排除；第二层出站过滤用 `iptables-legacy` 而不是 nft（B 批，见 Docker 待办）；按 UID 选流量会带来“内核代发的包没有 UID”这一整类问题，Docker 的无选择器规则天然没有。把 DNS 改写到 `127.0.0.1:40` 还有一个问题：Docker 给容器设了 `net.ipv4.ip_unprivileged_port_start=0`，普通用户也能绑定 40（2026-11-30 以 uid 1007 实测 TCP、UDP 都成功），核心停着时谁都能占住它来应答 DNS。
- **上游握手失败就拒绝启动** 不进 Docker：容器已经在跑，上游坏了更要能登录进去修。
- **无选择器的终结规则、开机自动开启** 不进 VPS：会接管 root 和其他账号；默认 OFF 是远程机器最后的退路。
- **没有归属记录就拒绝清理（VPS 的做法）** 不进 WSL：WSL 的内核状态可能比发行版活得久，`boot-off` 必须能在没有记录时清理。
- **只放 TUN 的独立命名空间（xq-tun）** 不进任何一套：核心要 `SYS_ADMIN`，容器会失去 SSH 和局域网直连。
- 第二轮评估后不进 Docker：
  - 健康检查探上游：上游 Karing 在会睡眠的 Windows 上，健康状态会来回跳，冲淡“防护被破坏”这个信号。
  - 配置改为从宿主机挂载：单文件挂载会钉住 inode，用编辑器改完容器看不到。
  - WSL 的启动记录（INVOCATION_ID）、`iif lo`、命名空间检查、开启前握手。
  - 用 tc、VRF 或 nft 做第二层：要宿主机多加载模块。
  - 邻居表技巧、卡死核心的看门狗。
- 第三轮（2026-12-07）评估后不进 Docker：
  - 诊断时发公网 ICMP 回显：只有换核心或改配置才会改变结果，`config.py` 的静态检查覆盖每一种配置，`docker-cycle.sh` 带对照验证核心本身；每次诊断往 TUN 里发包、最多多等 1 秒不值得。
  - 把邻居表里的公网条目当作强绑网卡的痕迹报告：只能事后发现，条目何时回收说不准，ipvlan L3 不做 ARP、不留痕迹；B 批的出站链在邻居解析之前就丢包。
  - 监视 TUN 的 ifindex、变了就重启核心：治标。核心改从标准输入读配置以后，`SIGHUP` 不会再重建 TUN。
  - `upgrade.sh --list`、备份带摘要、回滚前跑当前检出的检查：回滚就是回到旧版本，当前的 `docker-cycle.sh` 验证不了旧版本，会拒绝现有的两份备份。只保留“不接受 `.partial`”。
  - 宿主上检查容器的 `HEALTHCHECK`、`--init`、TUN 设备、能力和 sysctl：都在创建容器时定死，后三项容器能运行就已证明。只保留能用 `docker update` 改的重启策略。
  - 入口按 VPS `trusted()` 的方式拒绝能被别人改写的配置：配置目录本来只有 root 能写，「部署文件」一项已会报告；拒绝启动会让一次误操作的 `chmod` 断掉公网。

## 待办

### Docker：需要在宿主机执行

现有容器已在 2026-11-30 用 `upgrade.sh` 升级并通过验收，见 [README 的验收记录](DOCKER_TUN/README.md#验收记录)。同一天又压平重建镜像并换上了新容器。`--rollback`、自动放回、新版 `install.sh`、「换上游」命令、宿主机上的 `--fingerprint` 比对及 `rebuild.sh --rollback` 仍待实机演练。

A 批（见上）已在 2026-12-03 用 `upgrade.sh` 部署并通过验收。`config.py` 的两项防呆和 `status.py` 那条关于 `docker cp` 属主的注释已随 A 批改正。

C 批（2026-12-07，见上）和 2026-12-06 的两处边界修正已在 2026-12-07 用 `upgrade.sh` 部署并通过验收：`--check`（11:54–11:55 UTC）和正式升级（14:01–14:02 UTC）各在隔离容器里跑一遍新的 `docker-cycle.sh`，都通过；ICMP 对照（去掉拒绝规则的核心会伪造回显，原先只有 WSL 上的实测）在 Docker 里同样成立。升级后容器里的 `docker-tun-status` 全部 `[PASS]`，包括「核心进程」和「SOCKS5 上游转发」（复核见下方审查记录）。两次原地升级写入容器写层，2026-12-09 重建后这些文件随 B 批进入 `:checked` 镜像。重建现在用 `rebuild.sh`（2026-12-07）：在宿主机上以现有容器为基底构建、隔离测试，再按原设置建新容器替换，新容器通过 `docker-tun-status` 才接过名字和重启策略，否则旧容器重新启动。12 月 7 日的离线验证：用假 `docker` 演练的 87 个测试全部通过（含每一次调用失败、收到信号、`kill -9`、断电之后的结局），逐处改坏 289 种都有测试失败，经七轮独立审查，确认的问题除两处外都已修正（两处都写进了 README：终端里两路输出偶尔先后错开；交接中途被打断后，自设的 `unless-stopped`、`on-failure` 重启策略按 `always` 恢复）；常规重建及预检已在宿主机通过，中断与换回场景仍为离线验证。用法见 [README 的「重建镜像」](DOCKER_TUN/README.md#重建镜像)。

B 批于 2026-12-09 在本机完成正式重建。预检和正式重建各运行一次隔离测试，均通过；新容器通过默认诊断后完成交接，`:checked` 指向 `1cd53ebeadbe`。`iptables` 和账号要先装进现有容器，再用 `rebuild.sh` 重建：它以现有容器为基底，并核对软件包和账号与容器一致。`upgrade.sh` 带不进去，它的隔离测试用的是旧镜像，`docker-cycle.sh` 一开始就拒绝并说明缘由。宿主还要满足两项：`/dev/net/tun` 允许容器内的 UID/GID 990 读写，宿主内核已提供 `ip_tables`。`install.sh` 新装时在构建前预检，本地无映射 Docker 按属主、属组及模式计算权限位；使用用户映射时由容器启动验证设备访问。`docker-cycle.sh` 缺 `ip_tables` 时一开始就拒绝。本次隔离测试验证了 UID/GID 990、过滤链缺失与恢复、核心退出后的公网拒绝及局域网选路。步骤见 [README 的「重建镜像」](DOCKER_TUN/README.md#重建镜像)。与下面原计划的对应：

- 第 1 项照计划做。`policy.py prepare` 每次在核心启动前用 `iptables-legacy-restore --noflush -w 5` 一次装好 `OUTPUT` → `docker-tun-egress`（放行 `lo`、TUN、`DIRECT_CIDRS` 和直连网段外的上游 `/32`，其余 DROP）和 `FORWARD` → `docker-tun-forward`（全部 DROP，即第 3 项），再用 `iptables-legacy-save` 核对；已经完好时不写。跳转总在第一条，别人的规则原样留在后面。装链的函数捕获所有异常（`iptables` 缺失、没有权限、出错、超过 20 秒、装上后核对不对，或者别的任何异常），只在日志里报告，`prepare` 的退出码不变；`iptables-legacy-restore` 报错时也再核对一次，因为它可能已经提交（计数器回填失败、提交后才超时被杀），日志里引出它报错的那一行。`docker-tun-status` 新增「出站过滤」（`policy.py egress`），以 root 运行时核对，普通用户读不了规则，为 `[WARN]`；它不是 `[PASS]` 时，「DNS 应答」不再提示“问题在核心”。`docker-cycle.sh` 在临时容器中分别移除两条链的跳转，检查诊断能定位缺失项，并核对核心恢复后两条链的结构；新容器内已实测普通用户对 `203.0.113.9` 强绑 `eth0` 的 UDP（立即返回 `EPERM`）与 `ping -I eth0` 不建邻居项且精确命中 `docker-tun-egress` 的 `DROP` 计数（`[3:150]`），卸下过滤链的反例对照与 root `SO_BINDTODEVICE` 的 TCP 超时留给独占网络环境验收。启动前只预留空闲接口名；已有同名的 TUN/TAP 或其他网卡均不加入例外。运行中按接口和路由核对。解析器按 save 的记录边界区分裸名字和已知扩展的多行字符串；有歧义的多行参数报告解析失败。宿主内核没有 `ip_tables` 时，日志和「出站过滤」都说明要在宿主 `modprobe ip_tables` 再重启容器。
- 第 2 项照计划做。入口改为 `setpriv --reuid=990 --regid=990 --clear-groups --inh-caps=-all,+net_admin,+net_raw --ambient-caps=-all,+net_admin,+net_raw --bounding-set=-all,+net_admin,+net_raw --no-new-privs`。「核心进程」核对 `Uid`、`Gid` 四项都是 990、没有附加组，`CapPrm`、`CapBnd` 不超出这两项。`docker-cycle.sh` 按数字断言 UID、GID，五组能力都恰好是 `0x3000`；核心的 fd 0 以核心账号的文件系统身份（`setfsuid`、`setfsgid` 为 990）去读，同时核对核心可转储（`/proc/PID/fd` 属 990），这样一次性测试容器不必加 `SYS_PTRACE`，能力与正式容器相同，诊断里若有要靠 `SYS_PTRACE` 才读得到的东西，测试会先暴露出来。镜像缺账号或 `iptables` 时，Dockerfile 的检查和 `docker-cycle.sh` 都先拒绝。换了 UID 带出的几处一并处理：核心的命令行关掉入口的空转管道（bash 不给 `{var}` 打开的描述符设 close-on-exec，否则核心持有 root 入口的一个读写管道）；容器里的 `/dev/net/tun` 权限位不允许 UID/GID 990 读写时，核心起不来，「核心进程」在失败的一步是 TUN 时指出设备的权限；`config.py` 拒绝写日志文件（`log.output`）和启用缓存文件（`experimental.cache_file`）的配置，UID 990 在 root 的目录里建不了文件，而 `sing-box check` 不会发现。B 批镜像保留 `NET_RAW`。12 月 9 日的后续原地升级已从核心的五组能力中移除 `NET_RAW`，入口、诊断及隔离测试同步收窄到 `NET_ADMIN`。配置校验拒绝 `dhcp`、`mdns` DNS 服务器及启用 `tls_spoof` / `tls.spoof` 的配置。
- 第 3 项评估后改了做法，不用 `--sysctl net.ipv4.ip_forward=0`：`rebuild.sh` 只许新容器的镜像、名字和重启策略与旧容器不同，加 sysctl 就得手工替换；容器里的 `/proc/sys` 只读，入口也改不了。改为第 1 项里的 `FORWARD` 丢弃链：什么都转发不出去，由同一项检查核对。测试核对 FORWARD 的首条跳转和专用链的 DROP 规则。与关掉转发的区别只在 ICMP：TTL 用尽、需要分片、重定向这几种回应是内核在转发钩子之前发的，仍会回给直连网段内把路由指向本容器的对端，无害。`rp_filter` 为 1，只有反向路由经 `eth0` 的来源（网桥上的容器、宿主、经宿主的局域网）够得着这个入口。
- 三项低优先级改动也已完成。sshd 启动后不到 10 秒就退出时，入口先跑 `sshd -t`：配置写坏了就直接记 `sshd rejects its configuration`，与随后重试的说法相同，只记一次；否则仍是端口或地址的提示。`docker-cycle.sh` 让写坏的配置保留 13 秒（至少经过一次重试），断言 SSH 仍关着、诊断失败，再修好。`prepare-core.sh` 的 curl 加了 `--disable --proto '=https' --proto-redir '=https'`。
- 动手前先按上游源码核对了设计依赖的说法，每条由一个代理查证、另一个代理反驳：iptables 1.8.7（`--noflush` 下声明已有的链会清空、缺的会创建，按内容 `-D`、`-I 1`，整表在 `COMMIT` 一次提交，任一行失败什么都不提交，`-w 5` 的写法，`save` 的输出格式；Ubuntu 22.04 的包提供三个 legacy 命令，维护脚本只改 alternatives），Linux 5.4（含 Ubuntu 5.4.0-150 的补丁：强绑网卡的查表失败后按同链路处理，`OUTPUT` 丢弃让 UDP 得到 `EPERM`、不建邻居项，TCP 的 SYN 被丢后一直重传；新命名空间里第一次 `save` 就建出空的 filter 表），util-linux 2.37.2 的 `setpriv` 与能力计算，sing-box 1.14.4 和 sing-tun 以 UID 990 运行这份配置。被推翻或修正的只有细节，都已改进代码和文档：内置链行带实时计数（解析只看链名）；只有 `SO_BINDTODEVICE` 的 TCP 会挂起（约 127 秒），普通用户只能用 `IP_UNICAST_IF`、`IP_PKTINFO`，TCP 不认它们；关转发与 `FORWARD` 丢弃在 ICMP 上不同；Ubuntu 22.04 的 `iptables` 默认指向 nft，在容器里用它会让宿主加载 `nf_tables`，准备一步和 SSH 基础镜像因此把它改指 legacy；`/dev/net/tun` 须允许容器内 UID、GID 990 读写。
- 离线验证：策略 42、诊断 48、入口 35、安装 16、升级 43、重建 87，共 271 项通过。84 种变异中 83 种被测试检出；余下 1 种在链已检查存在后以 setdefault 读取同一列表，与原实现等价。第一轮 23 条发现，21 条确认修复，1 条驳回，1 条记录在重建准备说明。第二轮复核后修正了同名接口预留、多行规则解析、设备权限及准备步骤；共享网桥上的主动探测改为规则缺失与恢复的审计对照；新容器内已完成普通用户强绑 `eth0` 的包级 `DROP`（`[3:150]`、`EPERM`、零邻居项）与 UID 990 全链路转发实测，卸链反例与 TCP 超时仍待独占测试网络。两次宿主日志及回滚目标见 [Docker TUN 验收记录](DOCKER_TUN/README.md#验收记录)。

以下是 2026-12-07 定下的原计划，保留作记录。B 批，等下次重建镜像时一起做（都要在真实容器里跑 `docker-cycle.sh` 验证，`upgrade.sh` 带不进去）：

1. **第二层出站过滤**（来自 WSL、VPS 的 nft 守卫）：在容器里加一条 `iptables-legacy` 出站链，放行 `lo`、TUN、直连网段和上游 `/32`，其余丢弃。它确定性地堵住“绑定网卡走同链路回退”这条路；现在只靠网桥上没人应答 ARP，换成 macvlan 或 ipvlan 网络，或者宿主机开了 proxy ARP，就会真的泄漏。
   - 宿主机已加载所需模块（`ip_tables`、`iptable_filter`），镜像缺 `iptables` 包。可以先在运行中的容器里 `apt-get install iptables`（经 TUN 下载），再用 `rebuild.sh` 重建镜像（它核对软件包清单，快照之后再装的会让它停下重来）；Dockerfile 的检查加上 `test -x /usr/sbin/iptables-legacy`。
   - 由 `policy.py` 按同一份 `DIRECT_CIDRS` 生成链，用 `iptables-legacy-restore --noflush` 一次装好，用 `iptables-legacy-save` 核对；装不上时只报告（见下面 2026-12-07 定下的做法），不能让容器退出。
   - 不要加匹配 IP 选项的 u32 规则：它要宿主机再加载 `xt_u32`，而源路由包本来就会被宿主机丢掉。
   - 用 DROP 不用 REJECT（免得再加载模块），代价是绑定网卡的 TCP 连接会等到超时，要写进文档。容器里的 root 仍能清掉这条链，和路由层一样，健康检查以 root 运行时会报告。
   - 2026-12-07 定下（采纳反驳代理的修改）：链装不上时只报告（日志、`docker-tun-status` 和 `HEALTHCHECK` 失败），核心照常启动，不按“配置不可用”停掉核心。理由：链缺了，强绑网卡的路一样开着，核心停了也堵不上它；而修复要在容器里 `apt-get install iptables`，经 TUN 下载，核心不启动就装不了。在 macvlan、ipvlan 或宿主开了 proxy ARP 的网络里再回来重看。
   - 装链的函数要捕获所有异常（只捕获列举的几种时，`TypeError` 之类会让 `prepare` 失败、容器停掉）；`docker-cycle.sh` 等链恢复的时限要长于 30 秒的重启间隔，并区分链完好、缺失与恢复三种状态。包级对照须在独占网络中进行。
2. **核心改用专用 UID**（来自 WSL）：现在核心是 uid 0，能改写属于 root 的 `policy.py`、入口和 `/etc/passwd`，收窄能力挡不住。镜像里建系统账号，固定 UID 号；`setpriv --reuid/--regid/--clear-groups`，`net_admin`、`net_raw` 同时放进 inheritable 和 ambient；`docker-cycle.sh` 按数字断言核心的 UID。可以同时试去掉 `NET_RAW`。
   - 2026-12-07 补充：账号 `docker-tun-core`，UID 990。收益比原来写的大：uid 0 的核心能改写 `HEALTHCHECK` 每 60 秒以 root 运行的 `docker-tun-status`，进而以完整 root 改写绑定挂载进来的宿主家目录。
   - `docker-cycle.sh` 找核心进程已改为看 `/proc/PID/cmdline`（C 批）：没有 `CAP_SYS_PTRACE` 的 root 读不了别的 UID 进程的 `exe` 链接。2026-12-07 新加的 fd 0 断言（核心的标准输入就是 `0600` 快照）也要读这种链接，换 UID 时要给测试容器加 `--cap-add SYS_PTRACE`，或改用别的办法核对。
   - 「核心进程」再核对进程的 UID 就是这个账号（C 批已核对能力边界和 `no_new_privs`）。
   - 2026-12-09 在正式容器验证了降权后的 DNS、HTTPS 和 STUN UDP 转发，公网 UDP 与 HTTPS 出口一致。
3. （2026-12-07 新想法，没有评估）下次替换容器时加 `--sysctl net.ipv4.ip_forward=0`：容器的命名空间从宿主继承了 `ip_forward=1`，同一网桥上的其他容器或宿主若把路由指向本容器，可以借它进代理。这不是泄漏，只是多开了一个入口。

以下两项优先级低，随下次发新版顺手做（2026-12-08 已随 B 批做了，见上）：

- 入口的一句日志不准：sshd 启动后不到 10 秒就因配置写坏而退出时（例如刚启动就改错配置并重载），日志说的是“端口被占或地址绑不上？”。下一次重试时 `sshd -t` 会报出真正的原因，所以只误导几秒。2026-12-03 和 2026-12-07 的宿主机测试日志里都能看到这一行（12-07 的 `--check` 和正式升级各一次）。另外，`docker-cycle.sh` 在入口重试之前就修好了写坏的配置，所以真实 sshd 的拒绝分支（`sshd rejects its configuration`）从没在宿主机跑过。修这句日志时，可以让写坏的配置保留一次重试（等 12 秒以上，断言 SSH 仍然关着），顺便在真实容器里把这条分支跑一遍。

- `prepare-core.sh` 的 curl 加 `--disable --proto '=https' --proto-redir '=https'`。只影响新机器首次下载；归档的 SHA-256 已固定，收益小。

2026-12-08 核对 B 批时另发现一项配置冲突。2026-12-09 已在本机原地升级表号校验与核心降权，两轮隔离测试通过，正式容器的 UDP 与 HTTPS 出口一致。见 [Docker TUN 验收记录](DOCKER_TUN/README.md#验收记录)。

- B 批的 `config.py` 允许 TUN 入站显式设置 `iproute2_table_index`。`auto_route` 关着时核心默认挑一个没有规则引用的随机表，`route_address`、`route_address_set` 的前缀加进去也无害；可一旦显式写成 `2022`，核心启动时会把这些前缀加进策略表 `2022`、关闭时删掉，挂接后的核对会因为多出的路由失败。B 批的 `config.py` 和 `sing-box check` 都接受这个写法（已实测）。新版 `config.py` 在启动前拒绝显式表号。

评估过、不用做的：

- 健康检查顺带握手上游、配置改为从宿主机挂载、按上游网卡类型给警告（改成上面「已知限制」里的一句说明）：理由见「有意不搬」。
- `config.py` 拒绝 `auto_redirect: true`：`sing-box check` 要求它与 `auto_route` 同开，而 `config.py` 已拒绝 `auto_route`，启动前两道检查都会跑。
- `policy.py wait` 识别僵尸进程：核心是入口 bash 的子进程，bash 等待前台命令时就会回收它，`os.kill(pid, 0)` 随即报错。用同样的 bash 结构和真实的 `policy.py wait` 测过，核心 0.3 秒后退出，等待共 459 毫秒结束，退出码没有丢（bash 5.1）。

### WSL：迁移清单（到 WSL 机器上执行）

依据 2026-11-28 修订（`54c83b0`）的现行代码，`ctl` 指 `scripts/xq-proxy/xq-proxyctl`，行号是这一版的。都是读代码所得，每条提案都经过另一个代理反驳；要在 WSL 机器上实现、测试、验收。括号里的“原第 N 条”是 11-30 那份清单的编号。

现状（2026-12-10 晚些时候）：修订 F 在修订 E 之上做完“可选”中的“删掉 11-28 之前的迁移代码”，已通过离线、命名空间（含 root）、变异测试与独立代理审查，并于当天 15:47 由用户从修订 D 直接部署到 `workpcchris`、通过验收（修订 E 没有单独部署）；见[印证记录](#2026-12-10--修订-f删除-2026-11-28-之前的迁移代码验证与本机部署验收)。用户随后决定 WSL 不再增加功能，“可选”中余下的三项不做。以下是修订 E 时的现状。

现状（2026-12-10）：修订 E 做完第 5 条（`check` 命令）和第 18 条（`status` 探测上游），以及 OFF 状态报告同名 `xq-tun` 的一处后续修正，已通过离线、命名空间（含 root）、变异测试与独立代理审查，当时尚未部署（后来随修订 F 部署）；见[印证记录](#2026-12-10--修订-e实现与验证)。清单中只剩“可选”各项。以下是修订 D 时的现状。

现状（2026-12-09 晚些时候）：修订 D 做完第 11（README 写明 Python 3.11 以上）、12（`netns-check.py` 改按 `(st_dev, st_ino)` 比较，第 12 条至此全部做完）、16、17、19（核对后前提在本机不成立，见该条）、21、22、23 条和第 20 条中余下的四项，已通过离线、命名空间（含 root）、变异测试与独立代理审查，并于当日 19:06 部署到 `workpcchris`，通过 OFF/ON、`SIGHUP` 不重建 TUN 与冷启动 `boot-off`（`controller 51cacb56db50`）验收；见[印证记录](#2026-12-09--修订-d-与-vps-下一版实现验证与-wsl-本机部署验收)。仍没有做的：第 5 条（`check` 命令）、第 18 条（`status` 可选地探测上游）和“可选”各项。以下是修订 C 时的现状。

现状（2026-12-09 按修订 C 的仓库代码核对）：修订 C 做完第 13、14、15 条，以及第 20 条中 `state.json` 改名中断、`host-accept.py` 用法退出码两项（见各条下的「2026-12-09」和[印证记录](#2026-12-09--修订-c-实现离线隔离验证与本机部署验收)）；修订 C 已于 2026-12-09 部署到 `workpcchris` 并通过验收。以下是 2026-12-07 的现状，仍然成立：第 1–4、6–10 条已由修订 A、B 做完。第 5 条没有做：没有 `check` 命令，`status` 只返回 0 或 1。第 11 条的中断注入已做，但文档没有写测试要 Python 3.11 以上（在 3.10 上 `test_upgrade.py` 79 个、`test_install.py` 39 个错误，都是缺 `enterContext`）。第 12 条里 `netns-check.py` 仍比较整个 `stat` 结果。可选的“去掉 18400、18401”没有做。新增条目在本清单末尾「2026-12-07 新增」。

**下一修订先做**

1. **干净开启前验证真实的 DoH 路径**（原第 5 条，来自 Docker 安装器的 HTTPS 验证）：`SOCKS_PROBE`（`ctl:170-183`）在握手之后，经 Karing 对 `1.1.1.1:443` 做 SOCKS5 CONNECT，再以 `cloudflare-dns.com` 完成 TLS，这正是核心 DoH 走的路（`ctl:1031-1034`）。只用在干净开启路径（`ctl:1697`），修复路径保留单纯握手。最常见的故障是 Karing 开着而节点已失效：今天开启后整个 WSL 断网，直到 `xq_proxyoff`；改后拒绝开启，网络不变。
   - `preflight()`（`ctl:1081-1086`）现在只把退出码 3、4 映射成 Karing 的提示，新阶段要各有退出码和提示。
   - 订阅失效时 CONNECT 往往仍回 `05 00`，失败只在 TLS 阶段出现。提示写“经 Karing 的 TLS 失败（节点不可用、订阅失效或被拦截）”，不要写成证书问题。
   - `SOCKS_PROBE` 是 `str.format` 模板，新代码里的花括号要写双。
   - Karing 自己的规则若把 `1.1.1.1` 直连，节点已死时这项检查仍会通过；文档里写明这个局限。

**同一修订一起做**

2. **关闭和状态不把 nft 出错当成“没有表”**（原第 1 条）：`guard_loaded()`（`ctl:548-549`）改为 `nft -j list tables` 成功后再找表，`upgrade.py:875-885` 已是这种写法；`off_residue` 改用出错会抛异常的 `rules(family)`，不用出错时返回空列表的 `json_result`（`ctl:2099`、`ctl:1937-1939`）。
3. **命令超时变成检查项**（原第 4 条）：`run()`（`ctl:209-217`）把 `TimeoutExpired` 转成 `RuntimeError`，照 `upgrade.py:215-219`。现在一项超时会让整个 `status` 中止，关闭在清理完成后的最后一步报失败。
4. **状态检查问内核实际选路**（原第 8 条，来自 Docker、VPS）：在 `configuration_issues()`（`ctl:2197-2279`）加只读查询。`ip -j -4 route get 1.1.1.1 uid 65534` 应走 `xq-tun`、表 `20260`。核对 18388/18389 要用直连段内的目的地址（例如记录里的 Karing 主机）加 `ipproto udp dport 53 uid 65534` 和 tcp 形式，应走 `xq-tun`；用 `8.8.8.8` 查不出差别，它不在直连段，没有这两条也会走 18402。
5. **`check` 命令**（原第 9 条，来自 VPS）：只有开启且健康才返回 0；1 表示已开启但流量被阻断，是安全的；2 表示防护缺失，可能直连。“规则被改动”不一定会直连，单独说明。锁被别的命令占着时算跳过，不算失败。（2026-12-10 修订 E 已做，随修订 F 部署：0 为 ON 且健康；1 为已开启、防直连规则经两次核实但有别的问题；2 为无法确认没有直连，包括检查本身没有完成；另加 3 表示 OFF、4 表示锁被占用而跳过；规则被改动时另起一行 `说明：`。）
6. **快捷函数的返回码**（原第 2 条余下部分）：`xq_proxyon` 在控制器成功后只打印出口查询结果，不让它决定返回码（`proxy.bash:25-27`）。`xq_proxyoff` 每次直连查询第三方网站（`proxy.bash:35-38`），这是 11-28 修订有意保留的，去不去掉由你定。
7. **核心退出后一律重启**（原第 10 条一部分，来自 Docker）：`xq-proxy.service` 改 `Restart=always`，加 `RestartSteps=`、`RestartMaxDelaySec=`（要 systemd 254 以上）和 `StartLimitIntervalSec=0`；保留 `ConditionPathExists`，关闭删掉标记后不会再起。systemd 的重启计数不会因运行稳定而清零，和 Docker 的“运行 60 秒后重置间隔”不完全一样。
8. **修复式开启先校验再写配置**（原第 6 条）：在 `preflight`（`ctl:1774`）之后、`atomic(CONF, …)`（`ctl:1776`）之前调用 `check_candidate_config(s)`，去掉事后的检查（`ctl:1777-1779`）。
9. **核心账号 UID 变化后的孤儿规则**（原第 7 条，比原来写的更容易触发）：重复开启时，新 UID 在握手（`ctl:1774`）和 `install_routes`（`ctl:1786`）之前就写进记录（`ctl:1771`）。握手一失败就留下旧 UID 的 18401，此后 `owned_rule`（`ctl:1974-1977`）不认它：开启被拒，关闭悄悄留下它。最省事的修法是新 UID 在 `install_routes` 成功之后再写，约 5 行。
10. **`state.json` 存在但读不出**（原第 3 条）：关闭和 `boot-off` 把它改名为 `state.json.unreadable-<UTC>`，再用常量、`pwd.getpwnam('xq-proxy')`（要处理账号不存在）和 `gateway()` 推出需要的值。文件不存在时维持现状：没有记录时，连接跟踪区里的条目不算本功能的（`zone_conflict`，`ctl:719-729`）。
11. **测试**（原第 11 条）：把 `interrupt_at()`（`test_dns_reliability.py:2400-2540`）推广为对开启、重复开启（UID 或网关变化）、关闭里的每一次 `run()` 分别注入“失败”和“生效后中断”。断言关闭能收敛，状态不在有残留时报干净，下一次干净开启不被自己的残留挡住（第 9 条就属于这类）。README 写明测试要 Python 3.11 以上。（2026-12-09 修订 D：README 的“测试”一节写明 Python 3.11 以上。）
12. 小处（原第 10、12 条余下）：`state.json` 缺 `uid` 时只报 `'uid'`；`upgrade.py` 打印的验收第 5 步在 OFF 之后重启，证明不了复位；`--rollback` 没有信号保护；`netns-check.py` 比较整个 `stat` 结果；`install.py` 在输出为空时抛未处理的异常；关闭完成时记下清掉了什么。（2026-12-09 修订 D：`netns-check.py` 按 `(st_dev, st_ino)` 比较；其余几项修订 A、B 已做，第 12 条全部做完。）

**可选**

- 去掉 18400、18401 两条规则，让核心按目的地址经直连段规则到 Karing（来自 Docker）：从根上消除第 9 条，也关掉“nft 清空后，UID 999 的任何进程可直达任意地址”。只用“网关在直连段外就拒绝开启”这种严格做法，不要加主机 `/32` 规则，否则会把同类孤儿问题带回来。代价比看上去大：`netns-check.py` 的主拓扑把 Windows 主机放在直连段外，要整体重做。（用户 2026-12-10 决定 WSL 不再增加功能，不做。）
- 删掉 11-28 之前的迁移代码（旧 TUN 解析器迁移、DNS 入口从 1053 搬到 40），约 200–300 行。`install.py` 和 `upgrade.py` 都只从干净状态安装，这些代码已走不到。行为不变，单独做一个修订。（2026-12-10 修订 F 已做并部署：控制器删 259 行、加 83 行，另删了旧形态 `18402` 的替换。核实时发现“走不到”对经 `install.py`、`upgrade.py` 的路径成立，但有例外：在 ON 状态下手工替换 2026-11-27 及更早的控制器时会走到，修订 F 起这种状态下旧 `18402` 算别人的规则、旧 resolver 按普通 resolver 对待；首次 ON 拒绝悬空链接的检查与迁移代码共用 `safe_snapshot`，保留；`install.py` 借用控制器的 `managed_dns`、`TUN_DNS`，挪进了 `install.py`；记录仍写 `dns_port=40`，回滚到旧控制器时才不会被当作待迁移。）
- 只报告的定时检查（来自 Docker 的 `HEALTHCHECK`）：依赖第 5 条的 `check`；锁被占时算跳过；排在 `xq-proxy-boot.service` 之后。（用户 2026-12-10 决定 WSL 不再增加功能，不做。）
- 真实核心的命名空间测试（来自 VPS 的 `core-check.py`）：真实配置的 DoH 要换成测试用上游，而控制器把任何与 `config(s)` 的差异报为漂移，要先想好怎么替换。（用户 2026-12-10 决定 WSL 不再增加功能，不做。）

**2026-12-07 新增**（审查修订 A、B 和对照 Docker C 批所得；行号是修订 B 的，问题都在离线替身或代码里复现过，没有在 WSL 机器上验证）

13. **损坏状态下的关闭可能永远清不完 DNS 映射**：`state.json` 读不出而被改名留存后，关闭时没有 `uid`，`ctl:2191` 的条件不成立，于是在删除映射期间仍挂着带 DNS 改写的完整守卫，新的 DNS 查询不断产生新映射。离线替身里连续三次关闭都返回 1，网络一直不通。修法：这条路径上用 `pwd.getpwnam` 取核心账号的 UID（`on()` 已这样做）装上停止形态的守卫；账号不存在时装不带核心例外的停止形态，或先删掉 `dns_nat_output` 链。加一个回归测试：删除映射时若改写链还在就补出新映射。
    - 2026-12-09（修订 C，2026-12-09 已部署）：按修法做，账号不存在或记录里没有网关时只删 `dns_nat_output` 链（不往 `dns_zone_output` 再插拒绝规则：没有被改写的 53 端口流量仍由 `output` 链和策略路由挡住），删后再列一次确认。取来的 UID 只用于这次载入的规则，不写回记录，否则 `18401` 不再按形状归属。用户 2026-12-09 要求把“修好后能继续升级”写进验收：离线测试中，OFF 收敛后 `upgrade.py` 的 `off_residue()` 读同一台模拟机器是干净的 OFF，`--check` 通过、`--install` 完成。真实内核上（rootless 命名空间，约 840 条映射时开始 OFF、查询不停）修订 C 三种情形都收敛，修订 B 有两种情形失败。
14. **升级器：中途失败的回滚或恢复不挡下一次升级**：`upgrade.py:1848` 只把 `rolling-back` 当作阻挡，`rollback-failed`、`restore-failed` 时 `--check`、`--install` 照常通过，会把新旧混杂的文件当作“升级前”备份。修法：这两种结果也进 `Plan.blockers()`，要求先 `--rollback` 那份备份。
    - 2026-12-09 用户的意见，原话：“第 14 条尤其容易只修一半：当前 --rollback 发现文件已经恢复、systemd 也已刷新时，会直接返回成功。如果只把 rollback-failed、restore-failed 加进阻挡列表，失败记录可能一直留着。应覆盖完整过程：失败记录挡住升级 → 重新回滚并核验 → 记录收尾 → --check 恢复通过。”
    - 2026-12-09（修订 C，2026-12-09 已部署）：三种未收尾的结果（含 `rolling-back`）只要还能回滚就无条件阻挡，没有文件要替换时也一样；`--rollback` 从干净的 OFF 放回、需要时重载，再核对每个文件和两个单元的 `NeedDaemonReload=no`，写下清单后才改为 `rolled-back`（原结果进 `history`），文件和 systemd 都已恢复时只核对并收尾；清单写不下时记录保持未收尾。另补三处：`--install` 的自动恢复也核对 `NeedDaemonReload`（否则重载退出 0 却没有载入时记 `restored`、不阻挡）；恢复失败的提示不再建议手工 `daemon-reload`（那正是陷阱的入口），改为给出 `--rollback`；文件之后被改成别的内容的记录不能再回滚，只列出、不阻挡，并在之后通过核验的升级中写下 `superseded_by`，有能回滚的未收尾记录时拒绝回滚其他备份，避免互相卡死。完整过程由离线测试覆盖，宿主上没有演练失败记录。
15. **宿主验收的 TCP 防直连在守卫缺失时也报 PASS**：`tests/host-accept.py:467` 把 `EHOSTUNREACH` 一律记为通过，而守卫不在时，强绑网卡的连接因 ARP 失败也在约 3 秒后得到同一个错误。修法：只在很快（例如 2 秒内）得到这个错误时记 PASS，否则记 FAIL 并说明只是 ARP 没人应答；加一个 3 秒后才报错的测试。
    - 2026-12-09 用户不同意上面的修法，原话：“第 15 条的“两秒”可以帮助诊断，但单靠耗时不能证明守卫命中；证据不足时用现有的 UNVERIFIED 更准确。”命名空间实验也表明耗时不可靠：守卫和表 `20260` 的黑洞都不在时，强绑网卡的 SYN 经网关发出，路由器立即回 ICMP，0.0 秒就得到 `EHOSTUNREACH`，`eth0` 上也没有邻居条目。
    - 2026-12-09（修订 C，2026-12-09 已部署）：PASS 要求套接字错误队列中是本机地址发来的 ICMP 3/13（或没有 ICMP 的 `EPERM`、`EACCES`），并且探测前后 `eth0` 上都没有 `1.1.1.1` 的邻居条目；新出现邻居条目或 ICMP 来自别的主机记 FAIL；其余证据不足的情形记 UNVERIFIED，耗时只作提示。`workpcchris` 修订 B 运行时只读执行仍为 22 条 PASS。
16. **`upgrade.py --list` 的三个问题**：首次安装备份的名称只认十六进制，2026-11-14 用 `mkdtemp` 建的真实备份被报“无法核验”、返回 1（`upgrade.py:102`）；安装停在最后的开机自启检查时仍报“首次安装完成”（`:1927`，修法是让 `install.py` 在最后一步之后写完成标记）；测试只有一个完整、十六进制命名的记录，只看 `--list` 的 6 个变异有 5 个存活，要补 `mkdtemp` 名称、未完成的安装、`.bashrc` 副本异常、两份升级备份的情形。（2026-12-09 修订 D 已做。）
17. **`SIGHUP` 让核心重建 TUN**：`xq-proxy.service` 没有 `ExecReload`，但 `systemctl kill -s HUP` 或 `kill -HUP` 仍会让 sing-box 从配置路径重新加载、重建 TUN，而 `attach` 装的路由不会回来，WSL 断网到下次重启核心。修法同 Docker C 批：单元里 `StandardInput=file:<配置>`，`ExecStart=… run -c stdin`（systemd 236 以上，本机 255）；不要用 `/dev/stdin`，它会重新打开文件、照样重载。`attach` 对磁盘文件的核对不变。（2026-12-09 修订 D 已做并部署：本机对真实单元 `SIGHUP` 后，核心记 `reload service: decode config at stdin`，随后 `host-accept.py --expect on` 22 条 PASS、选路仍经 `xq-tun` 和表 `20260`。核心 PID 不变只说明没有重启，旧单元在进程内重载、重建 TUN 时 PID 也不变。）
18. **`status` 可选地探测上游**：`DOH_PROBE` 只在干净开启前用。默认 DNS 或出口检查失败时，若以核心账号再跑一次探测（Docker C 批的「SOCKS5 上游转发」），就能分清是节点死了还是核心卡住。（2026-12-10 修订 E 已做，随修订 F 部署：默认 DNS 探测发出了查询却失败时，以核心账号绕过核心、经 Karing 发同一个 DoH 查询，限时同为 4 秒；上游失败按阶段指向 Karing 或节点，上游正常则复测，核心为同一进程且复测仍失败时才判断在核心，建议 `systemctl restart`；`status --upstream` 单独探测。`status` 不查出口，出口检查失败时的探测没有做。）
19. **LSRR、SSRR 的说法不准**：README 第 316 行和 `netns-check.py:3109` 说普通用户设置 LSRR、SSRR 会得到 `EPERM`。主线内核对 LSRR、SSRR 不检查 `CAP_NET_RAW`，`IP_OPTIONS` 设置失败时返回的是 `EINVAL`；Docker 这台 5.4 宿主上普通用户设置成功。WSL 看到的 `EPERM` 多半是 nft 第 9、10 条规则拒绝了发送，那么它们保护的是所有 UID。改正文档；命名空间测试加普通用户发送者，并在卸下守卫后重做一次作对照。（2026-12-09 复核：前提在本机不成立。6.18.58 WSL 内核上，普通用户 `setsockopt(IP_OPTIONS)` 设置 LSRR、SSRR 本身就返回 `EPERM`，在没有任何 nft 规则的新命名空间里也一样，RR、TS 选项可以设置，在自己的用户命名空间里映射为 root 时都能设置；README 原来的说法对本机是对的，补上了这些证据和 5.4 内核上的差别。命名空间测试照建议加了应用 UID 的发送者和卸下守卫的对照，分开报告 `setsockopt` 阶段和发送阶段，修订 D 已做。）
20. **小处**：
    - 关闭状态下列不出规则、路由或映射时，`status` 说“存在残留配置”并建议 `xq_proxyoff`（`ctl:2898`），应说“无法核实”。（2026-12-09 修订 D 已做并部署。）
    - `state.json` 不是普通文件时，在 `os.rename` 和 `os.replace` 之间中断会丢掉恢复记录（`ctl:415`），`finally` 里应补完替换。（2026-12-09 修订 C 已做并部署。）
    - 关闭状态下 `status --quick` 把 VPN、Tailscale 等第三方路由算作“内核选路不符”并返回 1，完整 `status` 却报干净（`ctl:3136`）；只在查到本功能的表 20260 或 `xq-tun` 时算失败。（2026-12-09 修订 D 已做并部署。）
    - 关闭状态下的 `status` 不管已有的 `xq-tun` 接口，干净开启却因它拒绝（`ctl:2891`）。（2026-12-09 修订 D 已做并部署。）
    - `host-accept.py` 的用法错误返回 2，和“没有 FAIL、有 UNVERIFIED”同一个码（`:675`）。（2026-12-09 修订 C 改为 3。）
    - 将来若把第 11–14 条 nft 规则移植到 iptables，不要用 `! --uid-owner`：没有套接字的包也会匹配这个取反。
    - 守卫拒绝强绑网卡的发送之后，验收和命名空间测试可以再断言上联网卡没有这个地址的邻居条目，并以卸下守卫作对照。（`host-accept.py` 修订 C 起已核对邻居条目；`netns-check.py` 修订 D 已加，带对照。）
21. **文档**：README 第 411–490 行开启步骤没写修订 A 的 DoH 探测各阶段、`xq-tun` 占用拒绝、先校验再写、启动次数上限的变化（`ctl:2130` 和 `test_dns_reliability.py:3541` 的注释同样过时）；第 449 行的 journal 示例仍是修订 A 的 `controller 6b45c3c2b2e1`，修订 B 是 `a77a5d894e08`；第 754 行仍用旧的升级步骤编号；第 774 行在修订 B 的结果表下描述 2026-11-27 的宿主检查；第 792 行说 `xq_proxystatus` 带任何参数都返回 2，实际接受 `--local`、`--quick`、`--fingerprint`；全文 47 处“本修订”仍指 2026-11-28 修订（第 32、60、718 行等）。从零复现指南第 234 行的控制器摘要应为修订 B 的 `a77a5d89…`，第 542 行“升级到本修订”、第 618 行 `--netns` 结果的归属也要改成修订 B 的说法。（2026-12-09 修订 D 已做：README 中仍指 2026-11-28 的“本修订”都写明版本，开启步骤、journal 示例、验收步骤编号、`xq_proxystatus` 参数说明和 2026-11-27 的宿主检查归属已改；指南的三处也改了；`ctl:2130` 和测试中的启动次数上限注释也改了。）
22. **DoH 探测发的是 `GET`，核心发的是 `POST`**（2026-12-07 Docker 第三轮复核，仅对照代码）：`xq-proxyctl:273` 拼的是 `GET {path}?dns=…`，`test_dns_reliability.py:918、1504` 的替身和断言也只认 `GET`。在 Docker 机器上用同一版本 sing-box 1.14.4 实测，核心的 DoH 一律是 `POST /dns-query`、请求体为 `application/dns-message`，配置写 `method: GET` 也一样。Cloudflare 两种都收，所以现在不出错；换成只收 `POST` 的 DoH 端点时，`DOH_PROBE` 会把能用的上游报为失败、挡住开启。建议照 Docker `status.py` 改发 `POST`（加 `Content-Type: application/dns-message` 和 `Content-Length`），替身改为只收 `POST`、其余回 `405`。优先级低。（2026-12-09 修订 D 已做并部署。）
23. **核心配置的偏离检查放过重复的键**（2026-12-07 Docker 第三轮复核，仅对照代码）：`xq-proxyctl:2795` 用 `json.loads(CONF.read_text()) != config(s)` 比较整份配置，大小写不同的键会让两边不等、能查出来，但同一对象里重复的键 Python 只留最后一个，核心却会合并对象（Docker 机器上用同一版本 1.14.4 实测：第二个 `route` 保留了第一个里的 `auto_detect_interface`）。照 Docker `config.py` 加 `object_pairs_hook` 拒绝重复的键即可。配置由控制器自己写，只有手工改坏才会出现，优先级低。（2026-12-09 修订 D 已做并部署。）

**评估后不做**：黑洞改成 `unreachable`（黑洞返回的 EINVAL 是独有的诊断信号）；改用 sing-box 的 `auto_route`、`strict_route`；去掉 DNS 改写（本地解析器只能这样接管）；Docker 那条没有选择器的终结规则（会接管其他命名空间）；Docker 的整套规则归属审计；`attach` 在每次核心启动时补装防护；去掉 `state.json`；上游失效时自动关闭；把核心的 UDP 限到单个端口。

### VPS：迁移清单（到 VPS 上执行）

2026-12-09：仓库中实现了「2026-12-07 新增」的第 7、8、10、11 条和第 9 条的前四项，离线、root 命名空间（`netns-check.py`、真实核心的 `core-check.py`）和变异测试通过，没有立即部署，2026-12-10 部署到 Mico-system；第 9 条最后一项（探测再发一次 DoH 查询、`status` 可选地探测上游）没有做。见[印证记录](#2026-12-09--修订-d-与-vps-下一版实现验证与-wsl-本机部署验收)。

现状：2026-12-10 03:04 起 Mico-system 运行 2026-12-10 版（控制器 `6b50f9964b3a`，普通公网 UDP 经上游转发，见文末“VPS 普通 UDP 经上游转发”一节）；同日 01:08 至 03:04 运行 2026-12-09 版（控制器 `fd481e73a057`，部署前在本机以 root 通过三身份 `netns-check.py` 和 `core-check.py` 12 项，见文末“VPS 2026-12-09 版部署”一节）；2026-12-06 至 12-10 运行 `19b926ee9178`。下面第 2、3 条和第 5 条中的三项（超时转换、二进制摘要、出口查询失败返回 3）已在那次做完；第 1、4 条按单人 VPS 的取舍暂不做。新增条目在本清单末尾「2026-12-07 新增」。`ctl` 指仓库里现在的 `scripts/xq-user-tun/xq-user-proxyctl`。括号里的“原第 N 条”是 11-30 那份清单的编号。

**先做**

1. **不依赖 nft 的第二层**（原第 1 条，用 Docker 的方式）：加 `pref 18411 uidrange UID-UID lookup 20261`（`-4` 和 `-6`），在表 `20261` 为每个直连段（`LAN_V4`、`LAN_V6`）加 `throw` 路由；保留 18410 的 fwmark 规则，因为改道时内核查找不带 UID（`ctl:221-222`）。nft 表丢了（`nft flush ruleset`、nftables 服务重启或升级）以后，目标用户未绑定网卡的连接仍进 TUN，核心停着时进黑洞，DNS 仍进 TUN 被接管；孤儿 socket 的重传也走缓存的 TUN 路由。今天这时目标用户会悄悄直连。
   - 顺序：先加黑洞、`unreachable` 和 `throw` 路由，最后加两条规则；删除时先删规则（照 Docker 的 `policy.py:124-130`）。
   - 只阻断的形态要补 `oifname "xq-utun" drop`：现在它接受 `meta nfproto ipv4 oifname "xq-utun"`（`ctl:450`），有了 18411 就会变成经核心转发。
   - 优先级占用检查要覆盖 18411：`preflight`（`ctl:695`），以及 `install_routes`、`attach_routes`、`check`（`ctl:770`、`ctl:916`、`ctl:1002`）。修复式开启不跑 `preflight`，所以 `install_routes` 必须拒绝 18411 上的外来规则。
   - 按优先级、表和单个 UID 范围认自己的规则，只在 `check` 里比较 UID；删除时用从内核读到的选择器（WSL `ctl:1167` 的做法）。
   - `has_route` 只认 `dst == default`（`ctl:261`），`throw` 路由要另写匹配；`ip` 打印 `255.255.255.255` 时不带 `/32`。`path_fault` 的直连段探测要接受查表出错。
   - 副作用：目标用户公网连接的源地址变成 TUN 地址 `172.30.254.1`，会通告本机地址的程序（ICE、主动 FTP）看到私网地址。
   - 可选配套：`pref 18412 from 172.30.254.1/32 lookup 20261`，nft 表丢失后让内核代发的 RST 回到 TUN，而不是带着对端地址从 `eth0` 出去。只在做了 18411 时才有意义，也要进同一套占用检查。

**下一版一起做**

2. **从关闭状态开启前验证 TLS**（原第 6 条一部分，来自 Docker）：`check_upstream`（`ctl:744-763`）在握手之后经上游 CONNECT `1.1.1.1:443`，再以 `cloudflare-dns.com` 完成 TLS。应答要按协议读：先读 VER、REP 并要求 `05 00`，再按 ATYP 读完 BND.ADDR 和 BND.PORT，不能固定读 10 字节。整个过程一个约 8 秒的期限。
3. **核心单元 `Restart=always`**（原第 4 条一部分，来自 Docker）：保留 `RestartSec=2` 和启动次数上限。每次重启仍要过 `sing-box check`、`prepare`、`attach`；`off()` 先删标记再停服务，不会被重启。加一个检查单元文本的离线测试。
4. **核心改用专用 UID**（原第 8 条，来自 WSL）：单元写 `User=`、`AmbientCapabilities=`，`prepare`、`attach` 加 `+` 前缀。`attach` 和 `check` 要核对 `systemctl show -p MainPID` 对应进程的 UID 就是核心账号，否则修复式开启会让旧的 root 核心继续跑。`NET_RAW` 可能用不到。
5. **小修**（原第 4、5、6 条余下）：
   - `run()`（`ctl:85-90`）把 `TimeoutExpired` 转成 `RuntimeError`，`status()` 才能把它当一项异常（`ctl:1269`）。
   - 开关和修复写 journal。
   - 核心加载记录加上二进制摘要（Docker 的 A 批已这样做）。
   - `check` 用不同的退出码区分“可能直连”和“已阻断”。
   - 安装器在写系统文件之前先检查 `~/.bashrc`，最后的检查保留。
   - `xq_proxyon` 在出口查询失败时用单独的返回码（例如 3），并在文档里写明。
6. **`settings.json` 写坏时 `off` 仍能执行**（原第 2 条）：`off` 从可信、与本次开机匹配的 `state.json` 取 UID 和用户名。

**可选**

- 升级工具（原第 3 条，来自 WSL 的 `upgrade.py`）：`install.py --upgrade`，只在干净的关闭状态运行，备份、校验、失败自动恢复。摘要表要从实际部署的 `6b50f9964b3a` 开始（2026-12-10 03:04 起；从更早的版本升级还要同时改 `sing-box.json` 的两处），用可重现的 `dist/` 从 git 重建。做第 4 条时最好一起做，否则从干净关闭手工换控制器更省事。Docker 的 `rebuild.sh`（2026-12-07）有三点可以照搬：替换中每次改动系统状态的调用放进自己的会话（`setsid -w`；Docker 里是每次 `docker` 调用，VPS 上对应 `systemctl` 之类），Ctrl-C 或终端断开只到脚本，由它在调用做完后统一恢复，不会留下做了一半的操作；恢复之后按系统实际报告的状态核对，还差什么就打印要执行的命令；全部输出另经忽略这些信号的 `tee` 记日志，终端没了也留下结果。另有一条通用的：交接时先撤掉旧的那份自启动（Docker 里是把旧容器的重启策略设为 `no`，systemd 里相当于先 `disable` 旧单元），最后才给新的设上，这样中途被 `kill -9` 或断电打断，至多一份会开机自启，不会两份争用同一个端口。还有一条来自第二轮审查：以后要用到“某件事是什么时候发生的”，就在它发生时自己记到磁盘上，连同对象的标识（Docker 里是旧容器退下的时刻和容器 ID），不要事后去读系统的时间戳。旧容器每启动、停下一次，Docker 报的停止时间就变一次，systemd 的 `ActiveExitTimestamp` 也是这样。已经算出的结果（例如改动清单）在可能被打断的那一步之前就存盘。
- `set-upstream IP PORT` 命令（原第 3 条）：校验、生成、`sing-box check`、握手都通过后再写两份文件。权限和其他命令一样（`SUDO_UID` 为 0 或目标用户）；开启状态下在已持有的锁里走修复逻辑，不要再调用会重新取锁的 `on()`。
- 只报告的定时检查（原第 9 条，来自 Docker 的 `HEALTHCHECK`）：第 1 条做完以后，nft 表丢失意味着“仍经代理，只有本机解析器的 DNS 直连”，价值比原来低，到时再定。要做的话由 `on`、`off` 启停，不挂在核心单元上，并写一个目标用户的 shell 能显示的标记文件。
- 公网 UDP 作为安装选项（原第 7 条）：VPS 用的是同一个上游 `192.168.5.34:4066`，Docker 已实测它的 UDP 可用。默认关闭，53 端口接管规则放最前；`core-check.py` 断言 UDP 往返和“核心停止时不直出”。（2026-12-10 已在仓库实现：按用户的要求没有做成选项，直接与 Docker、WSL 一致；`core-check.py` 加了这两项断言。同日 03:04 部署到 Mico-system，见[验证记录](VPS_TUN/VPS-用户级TUN一键部署-验证记录.md#2026-12-10-版普通-udp-经上游转发)。）

**评估后不做**：
- systemd 的 `IPAddressDeny`/`IPAddressAllow` 或 `RestrictNetworkInterfaces` 加在目标用户的 slice 上：经 TUN 出去的包目的地址也是公网，按地址区分不了；按网卡限制又会挡住直连局域网。
- 完全用 `uidrange` 取代 nft 打标：内核代发的包没有 UID。
- 只靠路由挡住绑定网卡的 socket：内核会回退到同链路。
- 给 nftables.service 加 drop-in，在它之后重新执行开启。
- 照搬 Docker 的“没有状态文件”。
- `state.json` 损坏的恢复路径、控制锁的等待上限。
- `DynamicUser=`；不限次数的重启。

**2026-12-07 新增**（审查 2026-12-06 修订和对照 Docker C 批所得；行号是 `19b926ee9178` 的，都是离线替身里复现的，没有在 VPS 上验证）

7. **换了 sing-box 二进制后，`xq_proxyon` 不先检查就停掉能用的核心**：修复路径（`ctl:1116`）发现二进制被换就 `systemctl stop` 再 `start`，中间没有 `sing-box check`。新二进制不兼容时，用户被黑洞挡住，再执行 `xq_proxyon` 也修不好，只能 `xq_proxyoff`。修法：停核心之前先跑 `check_core()`，不通过就拒绝，旧核心继续运行，并指出是二进制还是配置的问题。（2026-12-09 已在仓库实现并通过测试，2026-12-10 部署到 Mico-system。）
8. **SOCKS5 应答的测试查不出按固定长度读**：`tests/test_lifecycle.py:1577` 那个“绑定地址是名字或 IPv6 时要读完”的测试，在不认 ATYP、少读端口、固定按 IPv4 长度读的三种变异下都通过，因为替身 TLS 不读底层连接。修法：替身 TLS 在连接里还有没读的字节时报错；或者像 Docker C 批那样用真实 TLS 握手（多余的字节会让握手失败）；再加一个未知 ATYP 的用例。（2026-12-09 已做：替身 TLS 在连接里还有没读的字节时失败；绑定地址用例改为 IPv4、名字、IPv6 各自整块和分两块，加多读一个字节和未知 ATYP 的用例。控制器原本就拒绝未知 ATYP。）
9. **小处**：
    - 探测的“约 8 秒总期限”在 SOCKS5 各阶段里没有真正执行（`ctl:777`），超时还会算到没开始的阶段头上；每次 `recv` 前按剩余时间设超时（WSL 和 Docker C 批都这样做）。（2026-12-09 已做，2026-12-10 部署。）
    - `status --quick` 不打印默认 DNS 的警告（`ctl:1358`），DNS 绕过代理时仍报“完整”。（2026-12-09 已做，2026-12-10 部署。）
    - `run()` 的超时被 `kernel_leftovers()` 吞掉（`ctl:1244`）：`conntrack` 卡住时 `off` 建议安装 conntrack，关闭状态的 `status` 返回 0，与 README 不符。（2026-12-09 已做，2026-12-10 部署。）
    - `SIGHUP` 同 WSL 第 17 条：单元用 `StandardInput=file:` 加 `run -c stdin`。（2026-12-09 已做，2026-12-10 部署。）
    - 开启前的探测停在 TLS，WSL 和 Docker 还发一次 DoH 查询、核对应答；`status` 可选地跑这个探测，分清节点死了还是核心卡住。（2026-12-09 没有做。）
10. **文档**：验证记录第 185 行说 `core-check.py` 改后没运行过，两行后又说它 12 项通过（而且它替换掉了新的探测函数，没有测到它）；`xq-user-tun/README.md` 第 77 行仍说“没有部署，没有在真实内核上重做验收”；镜像目录 `scripts/xq-proxy/README.md` 第 13 行仍说副本“现在”是 2026-11-28 修订，第 19 行的修订 B 没写部署状态，第 73 行的命名空间结果停在修订 A。（2026-12-09 已改：验证记录那一句写明当时的顺序和 `core-check.py` 没有测到探测，README 第 77 行写明 2026-12-06 已部署并通过 root 验收，镜像目录的三处已改并补上修订 D。）
11. **`check_config` 放过重复的键**（2026-12-07 Docker 第三轮复核，仅对照代码）：`xq-user-proxyctl:154` 用 `read_json`（普通 `json.loads`）读配置再逐段比较，大小写不同的键和多出的顶层键都能查出来，但同一对象里重复的键 Python 只留最后一个，核心却会合并对象（Docker 机器上用同一版本 1.14.4 实测：第二个 `route` 保留了第一个里的 `auto_detect_interface`）。`read_json` 加 `object_pairs_hook` 拒绝重复的键即可。配置由 root 所有、控制器自己写，优先级低。（2026-12-09 已在仓库实现并通过测试，2026-12-10 部署到 Mico-system。）

## WSL 机器上的印证记录

### 2026-12-03 · Ubuntu 首次安装后的移植评估

这次评估回答哪些做法值得带进本机 WSL。仓库和 `origin/main` 均为 `c88f87f`，`WSL_TUN/SHA256SUMS` 的 25 项通过，四个安装文件逐一 `cmp` 相同。运行环境为 `6.18.58.1-microsoft-standard-WSL2`，只读检查以 UID 1000、`CapEff=0000000000000000` 执行。

用户首次开启及随后的状态检查都报告配置正常，默认 DNS `10.255.255.254` 查询成功。本机首次开启记录为 `/home/wsl/xq-verify/first-on-20261203T154934Z-DjAidz.log`。新 Bash 的 `ip -4 route get` 显示，普通用户到 `1.1.1.1` 走 `dev xq-tun table 20260`，到 Windows 网关 `172.24.32.1` 走 `dev eth0`，到同一网关的 UDP 53 走 `dev xq-tun table 20260`。这些是内核选路结果；DNS 改写与 DNS 应答另由控制器检查。没有在运行中的 WSL 制造规则损坏、核心退出或关闭失败。

本次补查同一网关的 TCP 选路。UID 1000 执行 `ip -4 route get 172.24.32.1 ipproto tcp dport 4066` 得 `dev eth0`，改成 `dport 53` 得 `dev xq-tun table 20260`。以下表中行号均相对本提交。WSL 控制器为 `WSL_TUN/scripts/xq-proxy/xq-proxyctl`，VPS 控制器为 `VPS_TUN/scripts/xq-user-tun/xq-user-proxyctl`。

| 可移植的做法 | 结论和证据 | 建议 |
| --- | --- | --- |
| Docker 在接管前验证上游能转发；VPS 收满 SOCKS5 应答 | Docker 安装器确实经 SOCKS 请求 HTTPS（`DOCKER_TUN/install.sh:96`）。WSL 的 `preflight` 只读一次两字节握手（WSL:175、1078、1697），而 VPS:755 循环读满。离线给两个真实探测函数同一个合法应答，分两次各返回一字节，WSL 退出 4，VPS 退出 0；一次返回两字节时都成功。 | **优先做。** 两条开启路径都修短读。仅在干净 OFF 开启时加经 Karing 到实际配置端点的 CONNECT 和证书校验，覆盖 WSL:1032 的 `1.1.1.1:443` 和 `cloudflare-dns.com`。读完整协议应答，设置总期限，按失败阶段报告。TLS 成功只证明到端点的加密连接；如要报告“DoH 查询成功”，还需向 `/dns-query` 提交查询并校验 DNS 应答。保留 ON 后已有的默认 DNS 验收。坏节点的 REP、耗时及 Karing 是否对该 IP 直连，本次均未测。 |
| Docker、VPS 向内核查询实际选路 | `DOCKER_TUN/status.py:165`、VPS:927 都向内核查询；WSL:2004、2240 主要枚举规则和表内路由。上面四种选路给出了本机的正反对照。 | **优先做。** 保留规则枚举、nft 和 DNS 检查，另用普通非核心 UID 查公网、私网、私网 UDP/TCP 53。结果写明目标、接口和表；Karing 出站检查另用实际核心 UID。网关从当前状态取值。 |
| Docker 分项报告检查失败；WSL 升级器已有可靠的表枚举 | WSL:548 以一次 nft 返回码判表存在。离线给“表不存在”和“无权查询”两个错误，两次都返回 False。WSL:1937、2099 也可能把策略规则枚举失败当成空列表。Docker 的独立检查见 `DOCKER_TUN/status.py:308`，可靠枚举及超时转换见 WSL 同目录 `upgrade.py:876`、`:218`。 | **优先做。** 状态和关闭验收分开报告“确实没有”“无法核实”。子命令超时要点出失败项；会修改网络的操作遇到必要信息缺失就停止并报告。仅在统一执行函数里转换异常，还不能保证状态检查继续列出其余项。 |
| VPS 在每次核心启动前检查配置；Docker 限定配置的实际含义 | VPS:835 每次 `prepare` 先调用 `check_config`。WSL:1492 在启动前记摘要，WSL:1523 在附加路由前比对启动记录；与预期配置的内容比较在 WSL:2260。若文件在自动重启前就已写错且语法有效，摘要仍可前后一致。另一路径中，修复式 ON 当前在正式文件写入后才做 `sing-box check`（WSL:1776）。这是两处不同的检查时机。 | **建议做。** 修复路径复用已有的候选配置校验（WSL:1052），通过后再替换；自动重启的 `prepare` 对同一次读取的内容比较 `config(s)` 并记录摘要，保留 InvocationID 和 `attach` 的复核。WSL 指定 Karing 出站接口是其设计的一部分，无须移植 Docker 的全局禁用绑定。 |
| VPS 在每次干净开启前检查 TUN 名称是否已占用 | VPS:704 启动前检查；WSL 的 `install.py:705` 在首次安装时检查，之后干净 ON 主要检查规则、路由表和地址冲突（WSL:1575）。另一个程序后来创建的同名无地址接口不会造成子网路由冲突。此情形源自读代码。 | **可随开启预检做。** 成功枚举接口后发现已有同名接口就原样退出，报告设备名；只在干净 OFF 时应用。 |
| VPS 逐步中断测试，另设真实核心的隔离测试 | VPS `tests/test_lifecycle.py:3219`、`:3379` 覆盖开启、关闭的各步；`tests/core-check.py:465` 以真实核心验收。WSL `test_dns_reliability.py:2400` 已对特定中断点有覆盖。WSL:1771 在新 UID 的规则安装成功前已保存状态，网关或 UID 变化值得专测。 | **先做离线中断，再单列真实核心测试。** 对关闭、修复、UID 变更分别测试命令未生效与已生效后中断，验证重试清理本功能资源且不误删。状态应能识别过渡期间新旧规则各自的归属；不能仅凭挪动一行保存操作就断定故障窗口已消除。 |
| 健康检查和 Shell 开关返回码 | Docker `status.py:327` 区分本机检查和外部探测。WSL 的 `status` 在健康 ON 和干净 OFF 都返回 0（WSL:2312）；`proxy.bash:25` 的 ON 函数会把第三方出口站失败当作命令失败，`:35` 的 OFF 已避免这个问题。 | **小修先做。** ON 以控制器返回值为准，出口显示失败单独提示。若日后加供自动化调用的本机检查，分别定义 OFF、保护可证实但上游不通、防护缺失、无法核实以及锁忙；仅凭一个故障退出码不能声称所有流量已安全阻断。 |

本机 systemd 为 255，核心单元实测为 `Restart=on-failure`、`StartLimitBurst=5`。Docker 的限速重试（`DOCKER_TUN/entrypoint.sh:160`）有可借鉴之处；永久写错的配置同样会触发重试。先补上启动前配置检查和故障诊断，再决定是否扩展重启策略。WSL 已有专用核心账号、二进制及配置摘要、常驻黑洞和 nft 守卫、带回滚的升级工具；VPS 的单 UID 选流量、Docker 的整容器接管与这台机器的全局开关需求不同。

离线对照命令为 `/usr/bin/python3 -I -B /home/wsl/xq-verify/compare-wsl-preflight-c88f87f.py`，输出在 `/home/wsl/xq-verify/compare-wsl-preflight-c88f87f.log`。该脚本以普通用户运行，只在进程内模拟 socket 和 nft 调用。上游失效时的 Karing 应答和时限、自动重启遇到错误配置、真实网络异常后的关闭恢复均未在宿主上重演。

### 2026-12-04 · 本机复核、冷启动验收与第三轮对拍

只读复核（ON）：`sudo xq-proxyctl status` 返回 0，用时 0.43 秒；四个受管文件与仓库一致，核心启动记录的 `core_digest` 等于 `/usr/bin/sing-box`（1.14.4）的摘要，`invocation` 等于当前服务的 InvocationID；nft `output` 链最后一条 reject 为 0，核心 UID 的 reject 为 0，53 端口直连的 reject 为 0；普通账号的 reject 4 个包（240 字节）来自同时进行的 `curl --interface eth0` 强绑测试，该测试被拒绝；直接向 `8.8.8.8:53` 的 UDP 查询有应答（被改写到 `127.0.0.1:40`）；STUN 出口与 TCP 出口一致；IPv6 公网不通；`ping` Windows 网关成功。

普通用户执行 `ip -4 route get … uid N` 无需 root：UID 65534 到 `1.1.1.1` 走 `xq-tun` 表 `20260`，到网关 `172.24.32.1` 与 TCP 4066 走 `eth0`，到网关 TCP/UDP 53 走 `xq-tun` 表 `20260`；UID 999 到 `1.1.1.1` 走 `eth0`。IPv6 公网 `No route to host`。

冷启动（11:20，用户在 Windows 执行 `wsl --shutdown` 后重新进入）：`xq-proxy-boot.service` 为 `active (exited)`，日志 `boot-off completed: owned DNS mappings, routes and guard removed; controller a744affb0ad6`；`xq_proxystatus` 为“已关闭（恢复原网络）”、返回 0；`getent` 正常；直连 `curl https://api.ipify.org` 37 ms 失败，Windows 侧 `curl.exe --noproxy '*'` 同样 `Connection was reset`，`icanhazip.com` 与 `www.baidu.com` 直连 200，是线路对该站点的问题，不是残留；随后 `xq_proxyon` 健康，出口不变。

第三轮对拍新发现：**核心配置缺公网 ICMP 拒绝**。Docker（`DOCKER_TUN/sing-box.json`、`config.py` 把它列为必需）和 VPS 模板都有 `{"network": ["icmp"], "action": "reject"}`，WSL 的 `config(s)` 没有；ON 时 `ping 203.0.113.1`（RFC 5737 文档保留地址）0% 丢包、0.3–3 ms，是 gVisor 栈伪造的回包，上游断流时公网 ping 也全部“在线”。另有：运行期状态不核对部署文件的权限（Docker `files_status()`、VPS `trusted()`），`proxy.bash` 未清 `ftp_proxy`/`FTP_PROXY`，`status` 没有不联网的 `--local` 和版本指纹（Docker `status.py`）。这些与上面的迁移清单合并为修订 A 的计划（ICMP 拒绝、干净开启前验证 DoH 路径、内核选路检查、区分“没有”与“无法核实”、配置先校验再写入、`prepare` 核对配置内容、UID 孤儿规则、TUN 名称占用、退避重启、`state.json` 读不出、`proxy.bash` 返回码、部署文件权限、`--local`/`--fingerprint`，以及中断注入、逐处改坏和宿主只读验收脚本）。

观察项：ON 时有一次 `icanhazip.com` 解析等满 8 秒超时，随后 5 次解析 2–163 ms；核心日志级别为 `warn`，journal 中没有对应记录。

### 2026-12-04 下午 · 修订 A 实现、变异与审查验证及本机升级验收

按上节修订 A 计划完成实现并部署到本机 WSL（控制器 `6b45c3c2b2e1…`、`xq-proxy.service` `a8eeb9fecf95…`、`proxy.bash` `d20218c94525…`）：

- **落地的跨方案借鉴**：核心配置补上 `{"network": ["icmp"], "action": "reject"}`（来自 Docker、VPS）；干净 ON 前经 Karing 执行 `DOH_PROBE` 全链路验证（SOCKS5 握手读满 → CONNECT `1.1.1.1:443` 完整应答 → `cloudflare-dns.com` TLS 校验 → DoH 查询与非截断应答校验，来自 Docker、VPS）；`status` 增加 `ip -N -j -4 route get` 实际选路核查与自顶向下的部署文件非符号链接/root 独占检查（来自 Docker、VPS）；`guard_loaded()` 改用 `nft -j list tables`、`rules()` 错误不吞空、`run()` 转换超时异常（来自 `upgrade.py`、Docker）；修复式 ON 先校验配置再写入、`prepare()` 单次读取校验 `config(load())`（来自 VPS）；`replaced_uids` 集合消除多次核心 UID 重建的 `18401` 孤儿规则、干净 ON 预检同名 `xq-tun`（来自 VPS）；`xq-proxy.service` 改为 `Restart=always` 加指数退避 `2s → 60s`（来自 Docker）；`state.json` 损坏改名留存并清理；`proxy.bash` 修正 `xq_proxyon` 返回码、优先查 `icanhazip.com` 并补清 `ftp_proxy`（来自 VPS）；新增 `status --local`、`status --fingerprint`（来自 Docker）与普通用户只读验收脚本 `tests/host-accept.py`（含绑定物理网卡的 TCP + UDP 防直连探测）。
- **验证数据**：离线 5 套件（控制器 176、升级器 81、安装器 27、`proxy.bash` 8、`host-accept` 44）全绿；控制器全调用失败与生效后中断收敛测试通过；新逻辑 70 个单点变异体 100% 杀死；隔离命名空间 `netns-check.py` rootless 39 PASS / 1 SKIPPED、root 44 PASS / 0 SKIPPED，`test_upgrade.py --netns` 6 OK；独立对抗审查发现的 1 条 blocker、6 条 should-fix、5 条 nit 全部修复。
- **本机部署与实测**：`upgrade.py --check` → `--install` → OFF 态 `host-accept.py`（12 PASS） → `--rollback` 真实宿主回滚演练 → 再次 `--install` → 交互式 `xq_proxyon`（重复开启 MainPID 不变） → `systemctl kill -s KILL` 自动自愈恢复 → `xq_proxyoff` 后确认不自启 → 再次 `xq_proxyon` → ON 态 `host-accept.py` **21 PASS / 0 FAIL / 0 UNVERIFIED**（`203.0.113.1` 公网假 ping 已消除）；17:58 用户在 ON 状态下 `wsl --shutdown` 冷启动，新版 `boot-off`（`controller 6b45c3c2b2e1`）复位为 OFF，再 ON 健康。WSL 迁移清单中除归入“可选（修订 B）”的三项（真实 sing-box 隔离测试、定时只读检查、删除历史迁移代码）外已全部闭环。（2026-12-07 审查更正：第 5 条的 `check` 命令、第 11 条里“测试要 Python 3.11”的说明、第 12 条里 `netns-check.py` 的 `stat` 比较，以及可选的去掉 18400、18401，都还没有做，见迁移清单开头的现状。）

### 2026-12-04 18:36（UTC+08:00）· 修订 A 部署后的优化复核

本机安装的四个文件与 `c5b1623` 逐字节一致，WSL 清单的 27 项通过，VPS 下七个指定副本均与 WSL 一致。本机观察到核心处于 `active`（MainPID 880，本次启动后 `NRestarts=0`），复位单元为 `loaded/enabled`，本次复位 `Result=success`。UID 1000 的内核选路查询显示，公网经 `xq-tun` 表 20260，Windows 网关的 TCP 4066 经 `eth0`，同一网关的 UDP 53 经 `xq-tun`。这些选路查询不发包。

| 优先处理的条目 | 证据与范围 | 建议和验收条件 |
| --- | --- | --- |
| 损坏的状态文件在关闭中途出错后无法安全重试 | 模拟内核从 ON 开始，已有一条本功能的 DNS 连接。损坏状态文件后模拟一次 nft 查询失败，第一次 OFF 返回 1；第二次 OFF 返回 0，模拟 DNS zone 中仍有 1 条连接；随后 ON 返回 1，提示 zone 20262 已被占用。控制器在 `xq-proxyctl:386` 先移走状态文件，恢复所需的归属信息到 `:2101` 才保存。 | 让恢复凭据跨中断留存。重试 OFF 后要清掉本功能的连接，保留外来连接。仅有本功能残留时还要断言下一次干净 ON 成功。 |
| systemd 查询错误可能被算成干净 OFF | 在模拟内核的干净 OFF 中，让 `systemctl is-active` 返回查询错误，其余查询正常，`status` 返回 0 并打印“已关闭（恢复原网络）”。见 `xq-proxyctl:2461`、`:2734`。 | 读取并校验 `ActiveState`，分别报告已停、运行中、过渡状态和无法查询。查询失败时不能为干净 OFF 背书。升级器 `upgrade.py:711` 已检查命令退出码与属性是否齐全。 |
| 启动复位单元失去开机启用状态时，日常自检缺少提示 | 本机此刻确实启用，且已实测冷启动复位。读代码发现宿主验收对启动单元只核对文件摘要，升级器另查 `UnitFileState`、`LoadState` 和 `FragmentPath`（`tests/host-accept.py:361`、`upgrade.py:722`）。未在宿主禁用单元。 | 在本机检查中单列下一次开机的复位能力。模拟单元文件完好但未启用，应提示开机风险，保留当次网络状态和服务状态。 |
| 宿主验收的 IPv6 选路可能误报通过 | 读代码：`tests/host-accept.py:235` 把 route get 的非零退出统一返回为无路由结果，`:394` 直接记 PASS。因此连 netlink 权限出错也会被这一项记为已阻断；后面的 TCP 探测有独立结果。 | 仅在有明确不可达证据时记 PASS；工具/权限异常记 UNVERIFIED。用模拟命令结果分别覆盖，不动宿主 IPv6。 |

复现使用 WSL 已有的 `test_dns_reliability.py` 中的 `ControllerTests` 和 `FakeKernel`。上表前两项是离线实测，后两项的异常场景是代码核对。没有在宿主制造故障。发布文档仍有旧版预期：从零指南第 9 节仍要求核对 `a744affb0ad6`，第 12 节的编号步骤先 OFF 后重启；修订 A 实际应从 ON 重启，核对 `6b45c3c2b2e1`。修订 A 本次冷启动后、手动 ON 前的直连 DNS 和 HTTPS 仍缺当次记录，可留到下一次正常重启补测。

### 2026-12-05 · 修订 B 实现、离线/隔离验证与本机部署验收

按上节复核结论与日常查询改进在仓库实现并部署 **2026-12-05 修订 B**（控制器 `a77a5d894e08…`、`proxy.bash` `1a42807ada7f…`，两个 systemd 单元不变）：

- **修复上表全部四项可靠性缺口**：
  1. `set_aside_state()` 在改名留存损坏 `state.json`（普通文件优先 `os.link` 零空窗，目录/符号链接走 `os.rename`）的同时原子写入并 `fsync` 持久恢复记录（`phase='disabling'`、`unreadable_recovery=True`、`dns_zone=20262`、`dns_mark=0x02000000`），使首次 OFF 在任意步骤中断后第二次 OFF 仍能完整清理自有映射与无标记残留、保留外来连接，且中途 `on`/`prepare` 失败关闭、恢复完成自动清除标志。
  2. `core_unit_state()` 改用 `systemctl show --property=ActiveState --property=SubState xq-proxy.service`：systemd 查询报错时报告 `OFF，但无法核实是否还有残留`（退出 1）并拒绝干净 ON，`activating`/`deactivating`/`reloading` 等过渡态计入未稳定/残留。
  3. 控制器 `status`（`boot_unit_issues()`）与 `tests/host-accept.py`（`check_boot_unit`）独立核对 `xq-proxy-boot.service` 的 `LoadState`、`UnitFileState`、`FragmentPath`、`DropInPaths`、`NeedDaemonReload`：未启用或异常时单独提示下次开机风险并使独立 `status` 返回 1，不阻断当次 `on`/`off`/`boot-off`。
  4. `tests/host-accept.py` 的 `check_ipv6` 仅对明确的内核不可达应答（`Network is unreachable`、`No route to host`、`Address family not supported`）记 `PASS`，权限/语法/工具错误记 `UNVERIFIED` 且继续执行真实 IPv6 TCP 连接探测。
- **日常查询与备份盘点**：
  - 允许普通用户免密码运行 `xq-proxyctl fingerprint`、`status --fingerprint` 与 `status --quick`（不碰 root 状态目录、控制锁、`/proc/1/ns/net` 与 journal，`--quick` 首行明确声明未核查 `nft`/`conntrack` 的范围边界，同时核对运行期标记、单元状态、策略路由/路由表与有效选路）；`proxy.bash` 的 `xq_proxystatus` 支持 `--local`（`sudo`）、`--quick`（免密码）、`--fingerprint`（免密码）。
  - `upgrade.py` 新增只读 `--list`，区分升级备份（`xq-proxy-before-upgrade-*`，走 `load_backup()` 与 `metadata_problem()` 完整校验）与首次安装备份（`xq-proxy-before-install-*`，明确标注不可作为 `--rollback` 目标），损坏/畸形/未知条目统一报 `无法核验` 并返回 1。
- **验证与本机部署验收**：离线 5 套件（180 + 82 + 27 + 8 + 46）全绿，20 个单点变异体 100% 杀死，`netns-check.py` rootless 39 PASS / root 44 PASS，`test_upgrade.py --netns` 6 OK；本机用 `upgrade.py --install` 原地升级（备份 `/var/backups/xq-proxy-before-upgrade-20261205T124437Z-e666ee68`）后，OFF 态 `host-accept.py --expect off` **13 PASS**、新终端免密码 `--fingerprint`/`--quick` 返回 0、首次与重复 `xq_proxyon`（MainPID `342078` 不变）、ON 态 `host-accept.py --expect on` **22 PASS / 0 FAIL / 0 UNVERIFIED** 及升级后 `upgrade.py --list` 全部通过。

### 2026-12-06 · VPS 迁移清单第 2、3 条与部分小修（已部署到 Mico-system）

在 `VPS_TUN/scripts/xq-user-tun` 实现迁移清单第 2 条（从关闭状态开启前经上游 `CONNECT 1.1.1.1:443` 并完成 `cloudflare-dns.com` 的 TLS 握手，按 ATYP 读完应答，约 8 秒总期限）、第 3 条（`Restart=always`，附单元文本离线测试），以及第 5 条中的三项：`run()` 超时转为普通失败、核心启动记录加二进制摘要、`xq_proxyon` 出口查询失败返回 3（并加 `icanhazip.com` 备选）。另加 `status --quick` 与状态里的控制器指纹。nft 规则文本、策略规则和路由都没有变。第 1 条（`uidrange` 第二层）与第 4 条（核心专用 UID）按单人 VPS 的取舍暂不做：Mico-system 的 `nftables.service` 未启用，本机 stub DNS 在 nft 表丢失时也兜不住，而第 1 条要改规则文本并重做三身份验收。验证见 [VPS 验证记录](VPS_TUN/VPS-用户级TUN一键部署-验证记录.md#2026-12-06-开启前的转发探测核心二进制记录与快速状态)。同日以 root 通过 `netns-check.py`（三身份）和 `core-check.py`（真实 sing-box，12 项），随后不停核心、不重载规则地替换了控制器、服务单元和本机实际加载的 `xq-tun.bash`（控制器 `19b926ee9178`，核心 PID 不变），见 [归档说明](VPS_TUN/scripts/xq-user-proxy/README.md#2026-12-06-部署-2026-12-06-修订控制器服务单元与-xq-tunbash)。

同日 Docker TUN 修了两处边界：`status.py` 的 SOCKS5 握手应答循环读满，`entrypoint.sh` 以改名方式写 `/run/docker-tun.loaded`（离线 5 套件通过；当时未部署，2026-12-07 随 C 批部署）。

### 2026-12-09 · 修订 C 实现、离线/隔离验证与本机部署验收

按用户 2026-12-09 的要求（“WSL 修订 C 优先做第 13、14 条，并把“修好后能继续升级”写进验收”），在 `WSL_TUN/scripts/xq-proxy` 实现 WSL 清单第 13、14、15 条和第 20 条中的两项，细节见[脚本说明的“2026-12-09 修订 C”](WSL_TUN/scripts/xq-proxy/README.md#2026-12-09-修订-c)。只有控制器是受管文件中改动的一个（`072373a8…`），两个单元和 `proxy.bash` 不变；`upgrade.py` 的 `RELEASES` 已登记。同日 Codex 给出的计划还包括第 16、17、19、20、22、23 条等，按“可靠性修复不与新契约混装”的原则留给后续修订。

- 离线：控制器 186 项、升级工具 98 项、安装器 27 项、`proxy.bash` 8 项、宿主验收脚本 61 项，全部 OK；新增的测试在修订 B 的代码上失败。
- 隔离：rootless `netns-check.py` 39 条 PASS、1 条 SKIPPED（与修订 B 相同），rootless `test_upgrade.py --netns` 7 项 OK（1 项跳过）；root 的两条由用户运行：`netns-check.py` 44 条 PASS，`test_upgrade.py --netns` 7 项 OK。第 13 条另在 rootless 命名空间中对真实内核做了实验（不是仓库测试）：OFF 开始时约 840 条映射、查询不停，修订 C 三种情形都收敛，修订 B 有两种情形返回 1。
- 变异：手工逐处改坏 36 处，35 处有测试失败，1 处等价；第一轮存活的几处补了 4 项测试。独立代理逐行对抗审查未发现生产代码缺陷，检出并修复了 `test_dns_reliability.py` 新增 `upgrade_view()` 在非 `0022` `umask` 下未显式 `chmod` 模拟目录的 1 处测试环境问题。
- 宿主：修订 B 运行时，Claude Code 只读执行修订 C 的 `host-accept.py --expect on`，22 条 PASS，防直连 TCP 一行写明 ICMP 3/13 来自本机、`eth0` 上没有 `1.1.1.1` 的邻居条目。15:55 用户在自己的终端从干净的 OFF 部署（只替换控制器），OFF 13 条、ON 22 条 PASS；ON 状态下 `wsl --shutdown` 冷启动后 `boot-off completed: … controller 072373a8e6c1` 复位为 OFF，重启后 ON 仍为 22 条 PASS。失败记录收尾和损坏状态下的 OFF 只由测试覆盖。见[部署记录](WSL_TUN/WSL-全流量代理部署记录.md)。

### 2026-12-10 · 修订 F：删除 2026-11-28 之前的迁移代码、验证与本机部署验收

按用户 2026-12-10 的要求（原话见[脚本说明的“2026-12-10 修订 F”](WSL_TUN/scripts/xq-proxy/README.md#2026-12-10-修订-f)，“行为不变”要有证据），在修订 E 之上做，由独立代理实现，再与修订 E 的修复三方合并。2026-12-10 15:47 由用户在 `workpcchris` 从修订 D 直接部署（修订 E 没有单独部署），通过验收。

- 控制器 `2286fa54…`（删 259 行、加 83 行），其余三个受管文件不变，已登记进 `upgrade.py` 的 `RELEASES`；`install.py` 自带了旧版 TUN resolver 的识别。离线：控制器 203 项、升级工具 102 项、安装器 28 项、`proxy.bash` 8 项、`host-accept.py` 61 项，全部 OK；`netns-check.py` root 47 条 PASS、rootless 39 条 PASS 和 1 条 SKIPPED。
- 证据（合并修订 E 的修复之后，由没有参与实现的代理重新验证）：修订 F 的测试对修订 E 的控制器只在钉住有意变化的用例失败；修订 E 的测试模块驱动两版控制器的差分、三组按命令对齐的中断扫描（共 3054 处）和 80 种 resolv.conf 形态，规范化之后的差别都归到有意的变化或已说明的原因；修订 F 的记录交给修订 E、D 和 2026-11-28 修订都没有入口迁移、旧 resolver 提示，首次 ON 走干净路径；`upgrade.py` 从 8 个发布版各按 5 种顺序的演练与修订 E 相同，另演练了从修订 E 升级；变异 52 个中 47 个被发现、3 个等价，另 2 个补断言后被发现。
- 有意的变化只在不受支持的手工状态下：旧形态的 `18402` 算别人的规则（ON 拒绝，OFF 保留，要手工删除），旧版 TUN resolver 按普通 resolver 对待，没有 `dns_port` 的记录不再迁移，OFF 残留那句不再提 TUN DNS。
- 本机部署验收（`workpcchris`，+08:00）：15:47 `upgrade.py --install` 只替换控制器（备份 `/var/backups/xq-proxy-before-upgrade-20261210T074753Z-3eb17690`）；OFF 时 `check` 为 3；ON 健康，`check` 为 0，`status --upstream` 为 0（经 Karing 的 DoH 用时 0.8 秒），`host-accept.py --expect on` 22 条 PASS，重复 ON 核心 PID 不变；ON 状态下重启发行版（内核不变）后，修订 F 的 `boot-off` 删掉 ON 留下的 17 条规则、2 条路由和防直连表，复位为 OFF，随后虚拟机冷启动的 `boot-off` 计数为 0，再 ON 22 条 PASS。16:50 修订 F 的 OFF 拆掉运行中的 ON（17 条规则、2 条路由和防直连表，停止核心），`--expect off` 13 条 PASS，OFF 时 `check` 为 3、`status --upstream` 为 0，OFF 联网检查正常，再 ON 22 条 PASS。没有做：重启后首次 ON 前的 OFF 联网检查与第二终端检查、回滚演练。见[部署记录](WSL_TUN/WSL-全流量代理部署记录.md)的“2026-12-10 修订（修订 F）与验收”。
- 原机器部署验收（2026-12-11，America/Los_Angeles；2026-11-13 首次部署的那台，此前运行 2026-11-28 修订）：07:16 `upgrade.py --install` 从 2026-11-28 修订直接升级到修订 F（替换控制器、`xq-proxy.service` 和 `proxy.bash`，备份 `/var/backups/xq-proxy-before-upgrade-20261211T151600Z-aa47182a`），这条路径此前只有 `upgrade.py` 的演练。升级前只读运行修订 F 的 `host-accept.py --expect on`：18 条 PASS、4 条 FAIL，除三个部署指纹外，公网 ICMP 一项实测到 2026-11-28 修订的假 ping 回应（修订 A 所修的问题）；升级后 OFF 13 条、ON 22 条 PASS，OFF 时 `check` 为 3，ON 时为 0，`status --upstream` 为 0，ON 状态下 `wsl --shutdown` 冷启动后 `boot-off`（`controller 2286fa54b7c1`，计数为 0）复位为 OFF，再 ON 22 条 PASS。没有做：重复 ON、修订 F 的 OFF、重启后的 OFF 联网检查与第二终端检查、回滚演练。见[部署记录](WSL_TUN/WSL-全流量代理部署记录.md)的“2026-12-11 原机器升级到修订 F 与验收”。

### 2026-12-10 · 修订 E：实现与验证

按用户 2026-12-10 转来的 Codex 计划（第 5、18 条，以及 OFF 状态报告同名 `xq-tun` 的一处后续修正；Claude 审阅后执行，第一版实现经独立代理批评后修改，再经另一独立代理对抗审查：没有必须改的问题，4 处测试缺口补成子测试，4 处文档不准确已改正）。细节和部署步骤见[脚本说明的“2026-12-10 修订 E”](WSL_TUN/scripts/xq-proxy/README.md#2026-12-10-修订-e)。没有单独部署：`workpcchris` 2026-12-10 从修订 D 直接升级到包含它的修订 F（见上一节）。

- 控制器 `b326a0d8…`，其余三个受管文件不变，已登记进 `upgrade.py` 的 `RELEASES`。离线：控制器 215 项、升级工具 102 项、安装器 28 项、`proxy.bash` 8 项、`host-accept.py` 61 项，全部 OK。`netns-check.py` root 48 条 PASS（经 `sudo` 在新建的命名空间中运行）、rootless 40 条 PASS 和 1 条 SKIPPED，新增的一组在真实内核上核对 `check()` 的判定。变异 64 处全部有测试失败。
- 取舍：`check` 的 0、1、2 按“能不能确认没有直连”划分，另加 3（OFF）和 4（锁被占用，跳过）；0 和 1 只给经过两次核实的防直连规则，检查没有完成也是 2。上游探测只与真的发出了查询的默认 DNS 探测对照，用同样的 4 秒；上游正常时复测，核心在两次探测之间是同一进程、复测仍失败时才判断在核心，建议 `systemctl restart`（`xq_proxyon` 不会重启仍在运行的核心）。
- 留到下次改控制器时：`check()` 的说明（代码注释）把 `18400` 写成按 UID 选路，实际它只匹配从 `xq-tun` 进入的包（文档已改正，不影响判定）；上游判断按失败阶段给出，WSL 系统时间不准导致的证书错误、本机其他防火墙规则拦下核心账号到 Karing 的连接，也会被指向 Karing 或节点，可以在判断行里补上提示（现在写在局限中）。

### 2026-12-09 · 修订 D 与 VPS 下一版：实现、验证与 WSL 本机部署验收

按用户 2026-12-09 给出的 Codex 计划（Claude 审阅后执行，并经另一独立代理逐文件复核）。WSL 修订 D 的细节见[脚本说明的“2026-12-09 修订 D”](WSL_TUN/scripts/xq-proxy/README.md#2026-12-09-修订-d)与[部署记录](WSL_TUN/WSL-全流量代理部署记录.md)，已于当日 19:06 由用户在 `workpcchris` 部署并通过验收；VPS 2026-12-09 版见 [VPS 验证记录](VPS_TUN/VPS-用户级TUN一键部署-验证记录.md#2026-12-09-版2026-12-10-部署到-mico-system)，当时尚未在 Mico-system 上部署（2026-12-10 已部署，见文末）。

- WSL：控制器 `51cacb56…`、`xq-proxy.service` `db2771ef…`，已登记进 `upgrade.py` 的 `RELEASES`（同一天的两版标为“修订 C”“修订 D”）。离线：控制器 189 项、升级工具 102 项、安装器 28 项、`proxy.bash` 8 项、`host-accept.py` 61 项，全部 OK。`netns-check.py` root 47 条 PASS（经 `sudo` 在新建的命名空间中运行）、rootless 39 条 PASS 和 1 条 SKIPPED。变异 29 处全部有测试失败。独立代理在 `umask 0000` 沙箱下重跑 WSL + VPS 全部 7 个离线套件（共 551 项）并逐行复核 30 个改动文件与本机环境配置，未发现代码缺陷。
- WSL 本机实验与部署验收（`workpcchris`，+08:00）：部署前用临时单元核对 sing-box 1.14.4 在 `-c stdin` 时收到 `SIGHUP` 记 `reload service: decode config at stdin`、原实例照常运行，`-c /dev/stdin` 时照样重载，`StandardInput=file:` 由 systemd 以 root 打开；第 19 条在本机 6.18 内核上 LSRR、SSRR 的 `EPERM` 来自 `setsockopt` 的能力检查（没有 nft 规则的新命名空间里也一样），不是第 9、10 条。19:06 用户从干净的 OFF 执行 `upgrade.py --check`、`--install`（备份 `/var/backups/xq-proxy-before-upgrade-20261209T110647Z-41fd7157`，替换控制器与 `xq-proxy.service` 并 `daemon-reload`），OFF 验收 13 条 PASS；`xq_proxyon`（经真实 `POST /dns-query` 预检）开启后核心 `MainPID 94202`，执行 `sudo systemctl kill -s HUP xq-proxy.service` 后 `MainPID` 保持 `94202` 不变、服务 journal 记 `reload service: decode config at stdin`，紧接着 ON 验收 22 条 PASS；保持 ON 重启 WSL（给用户的步骤是 `wsl --shutdown`，实录里没有这条命令），19:09 虚拟机冷启动后 `boot-off completed: … controller 51cacb56db50` 复位为 OFF，再 `xq_proxyon` 后 ON 验收 22 条 PASS。
- VPS：控制器 `fd481e73…`、服务单元 `ff31808e…`（**2026-12-10 已部署到 Mico-system**，见文末）。离线：`test_lifecycle.py` 147 项、`test_portable.py` 16 项 OK（`dist/` 已重新生成）。root：`netns-check.py` 三身份 20 条 PASS，`core-check.py` 用真实 sing-box 1.14.4 从标准输入读配置 12 项 PASS（本机 WSL 内核，不是 Mico-system）。变异 16 处全部有测试失败。
- 主机环境（同一计划的第一项）：`/etc/wsl.conf` 加 `appendWindowsPath=false`（保留互操作），`code`、`explorer.exe` 改由 `~/.local/bin` 中的链接提供，`.bashrc`、`.profile` 的 PATH 追加去重，见 [WSL 开发工具配置](WSL_TUN/WSL-开发工具配置.md)第 8 节；密钥迁出 `.bashrc`、fnm 去重和删除 16791 端口函数在 2026-12-04、12-05 已经做完。19:09 虚拟机冷启动后核对生效：`PATH` 中 `/mnt/` 项为 `0`，`node`/`npm`/`npx` 解析到 Linux fnm 路径，`code`/`explorer.exe` 解析到 `~/.local/bin` 链接，跑 `core-check.py` 产生的 `dummy0` 一并消失。

## 2026-12-07 审查记录（Docker 机器）

- **对象**：`c88f87f..456b1a4` 的 9 个提交（WSL 修订 A、B 及其文档，VPS 的 2026-12-06 修订，Docker 的 `07fb831`）。
- **方法**：五个审查代理分块读代码、在离线替身里复现，每块的发现由另一个代理逐条反驳；只在本容器里以普通用户运行，没有改 WSL、VPS 的文件。
- **结果**：没有 blocker；报为 major 的两条复核后降为 minor（WSL 损坏状态下的关闭，即 WSL 第 13 条；VPS 换二进制后的修复路径，即 VPS 第 7 条）。确认 WSL 4 条 minor、9 条小问题，VPS 2 条 minor、4 条小问题，文档 17 条（另 1 条被反驳），都已写进上方两份迁移清单；本文件自己的过时说法这次已一并更正。Docker 的 `07fb831` 正确，缺的“改名写入”测试已由 C 批补上（改回直接写入时 `test_records_are_replaced_whole` 失败）。
- **Docker C 批与独立复审**：采纳了什么见「已经互相学到的」第三轮表，不搬的理由见「有意不搬」第三轮，离线测试、变异测试与本容器只读实测数据见 [Docker TUN README 的验收记录](DOCKER_TUN/README.md#验收记录)；宿主机上的 `--check` 与正式升级记在本节末尾。收尾时另对 C 批做了五块独立审查与反驳复核（39 条候选发现中反驳排除 23 条，确认并修复 16 条），补齐了回归测试与变异条目：
  - `entrypoint.sh`：OpenSSH 8.9 的 `ssh-keygen -A` 保存主机密钥失败时退出码仍为 0，改为同时检查标准错误输出，并抹去 `mkstemp` 随机后缀以保证持续故障只记一次日志；消除 `tests/test_entrypoint.py` 读取 `down` 状态与等待核心替身就绪的竞态。
  - `config.py`：拦截排在 ICMP 拒绝之前的 `hijack-dns` 使用空端口列表 `"port": []` 或含 0 的 `port_range`、以及前置 `route-options` 用 `override_port` 把 ICMP 端口改写为 53 的漏判；拒绝 `sing-box check` 不接受的 `method: "drop"` 与 `no_drop: true` 组合；`--copy-to` 拒绝指向源配置文件自身。
  - `status.py`：`doh_server` 校验端口范围及字段类型（畸形配置降级为只测握手，避免未捕获异常中断诊断），兼容 `server_port` 为 `0`/`null` 默认 443，省略 `dns.final` 时不错选无 `tag` 的后续服务器；核心未运行或配置改过未重启时不附加“核心卡住”提示；核心首次启动即失败尚无 `.loaded` 时报“核心没有在运行”而非旧入口；兼容核心退出途中 `cmdline` 已清空的窗口，并校验 `ready` 状态行的启动时刻为数字。
  - `tests/docker-cycle.sh`：消除核心起不来及恢复后的状态记录等待竞态，补充 ICMP 对照断言失败时的说明。
- **第二轮复核补充（升级前）**：按另一轮独立复核进一步补齐 3 项修正与 3 项加固：
  - `config.py`：`--copy-to` 改用目标目录下的 `tempfile.mkstemp` 随机独占文件并以 `0600` 替换写出（不再使用固定 `.new` 文件名，避免源路径叫 `.new` 时被移走，也保证私有配置快照不放宽权限）；另借 VPS 校验 TUN 入站的 TCP 53 和 UDP 53 都必须在其他转发/拒绝规则之前无条件命中 `hijack-dns`。
  - `entrypoint.sh`：`ssh-keygen -A` 补钥报错记录去重后仍继续执行 `sshd -t`，使只读目录下已预置配置指定密钥的容器能正常开放 SSH。
  - `status.py`：遇到自定义 DoH 参数（如 `headers`、非 GET `method`、自定义 TLS CA）或 `dns.rules`/`fakeip` 时，只探测到可复现阶段、写明实测端点并降为 `[WARN]`（不触发“核心卡住”提示，也不让升级器误回滚）；`--udp` 借 WSL 把 STUN 域名解析与收发纳入同一个单调时钟期限。
  - `tests/docker-cycle.sh` 与 `upgrade.sh`：循环测试增加 `/run/docker-tun.json` 权限 `0600` 及 TUN 上 TCP/UDP 53 均由核心接管应答的断言；`upgrade.sh --check` 在四个部署文件已与容器相同时仍执行隔离循环测试。
- **第三轮复核补充（升级前）**：另一轮复核报了 4 条（3 条 P2、1 条 P3），先在本容器的回环上用仓库的 sing-box 1.14.4 实测确认（不建 TUN、不改路由），再逐条修正并补回归测试与变异条目：
  - `status.py` 的 DoH 探测改发 `POST`，请求体为 `application/dns-message`：核心实际发的就是 `POST /dns-query`，配置里写 `method: GET` 也一样，原来的 `GET` 会让只收 `POST` 的上游被误报失败，进而可能让升级器回滚。第二轮把非 `GET` 的 `method` 当作无法复现的自定义项，这一条随之更正：`method` 不再降级。测试替身改为只收 `POST`、其余一律 `405` 的上游。在本容器里经现有上游实测新探针一次，0.79 秒得到应答。
  - `status.py`：顶层 `certificate`（核心所有 TLS 共用的信任库，`sing-box check` 接受）的 `store` 不是 `system`，或另加了 `certificate`、`certificate_path`、`certificate_directory_path` 时，探针无法复现核心的信任库，只探测到 `CONNECT` 并降为 `[WARN]`，写明 TLS 没有验证。
  - `config.py`：分开处理缺省、`null`、`[]` 和标量 `0`。实测缺省和 `[]` 时 53 与 8443 都被接管，`0` 与 `[0]` 都不接管，原来 `port: 0` 被当成“不限端口”而误判为接管了 53，`[0]` 却被拒绝。证明 DNS 接管的规则必须由 `port` 写明 53；任何 `hijack-dns` 规则都必须列出端口且不取反，否则普通业务流量也会被当成 DNS 接走（无论排在 ICMP 拒绝前后）。`docker-cycle.sh` 补上 8443 不被接管的反向断言。复核又指出 `port` 与同一条规则的 `port_range` 取并集（`port: 5353` 加 `port_range: 1:65535` 时 8443 也被接管）；实测规则引用的 `rule_set` 里的端口同样与 `port` 取并集，但不会放宽 `network`。于是接管规则不能带 `port_range` 或 `rule_set`，排在接管规则前、带了它们的规则也按可能接走 53 处理（实测 `port: 443` 的转发规则引用含 53 的规则集时，会先于接管规则拿走 53 的查询，原代码放过了这种写法）。
  - `status.py`：“核心卡住”提示要求「核心进程」「核心配置」都是 `[PASS]`；原来的 `False not in (running, loaded)` 会放过 `[WARN]`（现有容器的旧入口没有状态文件，正是这种情况）。
  - **复核时的追加发现**：派代理读 1.14.4 的源码（提交 `c005f35`），并构造能骗过校验的配置，交上来的 16 份都能过 `sing-box check`，按核心的读法却会接管普通流量或改掉上游。逐类在回环上或用 `sing-box format`（打印核心读到的配置）确认后修正：
    - `route-options` 的 `override_port` 会改写后面所有规则看到的目的端口。实测在接管规则前把 8443 改写成 53，8443 就被当成 DNS 接管；第二轮放行的“UDP 改写成 53”用例因此改为拒绝。现在任何 `hijack-dns` 之前都不能有改写端口的 `route-options`。`bypass` 不带出站时的改写只在预匹配里生效，并且随即结束预匹配，不会传给后面的规则；`route` 本身是终结动作。
    - 核心读键时按 ASCII 不分大小写，`config.py` 的 `.get` 区分大小写。实测 `{"port": 8443, "action": "reject", "Action": "hijack-dns"}` 接走了 8443；`sing-box format` 显示 `"Server"` 改掉了核心实际连接的上游，而 `config.py` 打印、`policy.py` 用来加直连规则的仍是原地址。现在除 `$schema`、`alterId` 和映射里用户自己的键（`headers` 等）外，键必须是小写 ASCII。开尔文符号、长 `s` 这类 Unicode 折叠核心并不做（实测核心报未知字段）。
    - 同一对象里重复的键：Python 取最后一个，核心会合并对象（实测第二个 `route` 保留了第一个里的 `auto_detect_interface`）。`config.py` 读文件时改为拒绝重复的键；转义后才重复的（`"port"` 与 `"\u0070ort"`）也一样，这种写法 `sing-box check` 接受。
    - 端口列表里的 `null` 被核心读成 0，现在端口必须是 0–65535 的整数。
    - TUN 的 `dns_mode` 为 `native` 或 `hijack` 时，入站在路由规则之前把发往 TUN 下一个地址的 UDP 不分端口当成 DNS 接管（`protocol/tun/inbound.go` 的 `JudgeFlow`，只读了源码，没有建 TUN 实测），现在只能是默认或 `disabled`。
    - 编码层面另测了 12 种写法（BOM、UTF-16、注释、尾逗号、`NaN`、非法 UTF-8、键里的 NUL、`5.3e1`、`-0`、两段 JSON 等），都至少被一方拒绝，没有两边都接受而读法不同的；其中注释、尾逗号、非法 UTF-8 和 `5.3e1` 核心接受而 `config.py` 拒绝，偏严。
    - 没有改：`reject`、`route-options` 规则上多余的小写键核心忽略、`config.py` 也不读，两边一致；另加的入站自己用 `override_port` 把流量送进不限入站的接管规则，那是另加入站的配置，不是 TUN 的流量。
  - 离线测试：策略 30、诊断 46、入口 32、安装 13、升级 43；变异共 38 种，37 种被杀死，1 种与原代码等价。
  - **宿主机 `--check`（2026-12-07 11:54–11:55 UTC）**：通过，现有容器没有改动；`entrypoint.sh`、`status.py`、`config.py` 不同，`policy.py` 相同。复核这份日志时，派一个代理把每一行对到产生它的代码，另一个专找回归，13 条疑点再各交一个反驳者。日志里没有意外的行：`TUNSETOFFLOAD`、`SIGHUP` 的 `reload service` 报错、8443 的 `endpoint not connected` 都在预期之内。找到 3 处小的覆盖缺口，都已补上，部署的四个文件没有再改：
    - 「配置经标准输入（0600）」原先只比内容和权限，入口误写成 `< "$config"` 也会通过（两份文件这时内容相同）；`docker-cycle.sh` 改为比较核心 fd 0 与快照的 inode。HEAD 版循环测试当年以 root 读过受限核心的 `exe` 链接，权限检查与此相同；这条新断言当时只在本容器模拟过正反两种情况，正式升级时在宿主机通过（见本节末条）。
    - C 批把建 `/run/sshd` 挪进了 `start_sshd`，建不了时的分支没有任何测试；补了单元测试（SSH 关着、按间隔重试、只记一次、核心不受影响），4 个变异体都被抓到。
    - `upgrade.sh` 对 `unless-stopped` 说“Docker 服务或宿主重启之后它不会自己启动”不对（没被 `docker stop` 停过时会启动），改为只有 `no` 说“不会”，其余说“不一定会”。这次没有触发，现有容器的策略是 `always`。
    - 新 `status.py` 的联网检查不在 `--check` 的范围内（隔离容器只跑 `--local`）；代理在本容器以普通用户运行新版，默认和 `--udp` 都返回 0，「SOCKS5 上游转发」0.76 秒 `[PASS]`。旧入口下「核心进程」为 `[WARN]`，与预期一致。
    - 离线测试：入口 33、策略 30、诊断 46、安装 13、升级 43。
- **正式升级（2026-12-07 14:01–14:02 UTC）**：宿主机 `bash upgrade.sh` 通过。日志与 `--check` 那次除时间戳、端口、进程号和连接编号外逐行相同，结尾换成备份与替换两行；核心 fd 0 的新断言第一次在真实容器里运行，通过。备份 `my-vscode-sandbox-20261207T140230Z` 里是 A 批（`c88f87f`）的四个文件。容器 14:02:31 UTC 重新启动后，在容器里以普通用户只读核对：四个文件与仓库逐字节相同；`docker-tun-status` 的 `--local` 11 项、默认 14 项、`--udp` 15 项全部 `[PASS]`，「核心进程」（PID 67，只保留 `NET_ADMIN`、`NET_RAW`，带 `no_new_privs`）和「SOCKS5 上游转发」（0.79–0.82 秒）都是 `[PASS]`。`docker ps` 在启动 17 秒时显示 `health: starting`，第一次 `HEALTHCHECK` 要到 60 秒，之后没有再看；`upgrade.sh` 收尾时以 root（与 `HEALTHCHECK` 同一身份）跑的默认诊断已通过，`--local` 以普通用户运行也通过。镜像没有重建，新文件只在容器写层。

### 2026-12-10 · VPS 2026-12-09 版部署到 Mico-system

部署前在 Mico-system 上重跑离线 147 + 16 项，以 root 跑 `netns-check.py`（三身份 20 条 PASS）和 `core-check.py`（真实 sing-box，12 项 PASS）。01:08 从干净的 OFF 替换控制器（`19b926ee9178` → `fd481e73a057`）和服务单元（`e2680aa0…` → `ff31808e…`），`daemon-reload` 后开启：`on`、`check`、`status` 都返回 0，核心换成新进程（`2573772` → `1648180`）。`systemctl kill -s HUP` 之后核心 PID 和 `NRestarts` 不变，journal 为 `reload service: decode config at stdin: unexpected end of JSON input`，表 `20261` 的路由仍在，与 WSL 修订 D 的做法和结果一致。nft 规则文本、策略规则和路由不变。经过与回退命令见 [归档说明](VPS_TUN/scripts/xq-user-proxy/README.md#2026-12-10-部署-2026-12-09-版控制器与服务单元)。没有做：`Restart=always` 的真实自动重启、换二进制修复路径的真机演练。

### 2026-12-10 · VPS 普通 UDP 经上游转发，部署到 Mico-system

照 Docker 和 WSL 的写法放开 VPS 用户级模式的普通公网 UDP：上游出站不限 `network`，拒绝规则只留 `icmp`，53 端口的接管规则仍在最前；控制器 `check_config()` 的期望值同步（`fd481e73a057` → `6b50f9964b3a`），nft 规则文本、策略规则、路由和服务单元不变。放开之前先测了前提：上游的 UDP ASSOCIATE 加 STUN 往返 6/6，本机 sing-box 1.14.4 接真实上游 6/6，出口都与 HTTPS 出口相同。`core-check.py` 加一项（owner 的普通 UDP 经核心往返，上联上只见核心自己的 socket），“核心被杀”一项加上普通 UDP 立即失败、不从上联发出；以 root 跑 `netns-check.py` 2 次（各 20 条 PASS）、`core-check.py` 3 次（各 13 项 PASS）。03:04 部署：没有经过 OFF，开启状态下把控制器和 `sing-box.json` 一起换掉，新控制器的 `on` 发现核心加载的不是磁盘上的配置而重启它（`1648180` → `2068376`，核心停了约 1 秒，期间 xuqian 被阻断、不直连）；`on`、`check`、`status` 都返回 0，加载的规则、策略规则和路由与部署前相同。部署后 xuqian 的 STUN 出口与 HTTPS 出口相同，NTP 和 53 以外端口的 DNS 有应答，`8.8.8.8:53` 仍被接管。三套方案的普通公网 UDP 现在都经上游的 SOCKS5 UDP；VPS 的房间模式（`xq_tun run`）这次没有改，同日 05:54 另行部署，见下一段。经过与回退命令见[归档说明](VPS_TUN/scripts/xq-user-proxy/README.md#2026-12-10-部署-2026-12-10-版控制器与核心配置)，依据见[验证记录](VPS_TUN/VPS-用户级TUN一键部署-验证记录.md#2026-12-10-版普通-udp-经上游转发)。没有做：xuqian 自己的 UDP 服务的应答、上游 UDP 中途失效、回退命令的真机演练。

同日 05:54，房间模式（`xq_tun run`）按同样的两处改动部署：替换 `/etc/xq-tun/sing-box.json` 和 `/usr/local/sbin/xq-tunctl`，由控制器重启房间的核心（`2460344` → `2530853`，从 `Stopping` 到 `Started` 0.23 秒，当时房间里没有程序）。命名空间、guard 和服务单元没有动，宿主的规则、策略规则、路由和用户级的核心与部署前相同。部署后房间里两个 STUN 服务器看到的出口都与 HTTPS 出口相同，NTP 和 53 以外端口的 DNS 有应答，53 端口的查询仍被接管；改动前同样的探测都是 `ECONNREFUSED`。部署前在无特权命名空间里按房间的布局测过（替身上游；核心停止后 UDP 和 TCP 都是 `ENETUNREACH`）。经过与回退命令见[房间模式的部署记录](VPS_TUN/VPS-TUN部署记录.md#2026-12-10普通-udp-经上游转发)。没有做：重跑 `verify.py`（它的宿主基线是 2026-11-13 的）、真机上的停核心断网、回退命令的真机演练。
