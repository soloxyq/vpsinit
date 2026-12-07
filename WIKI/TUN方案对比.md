# 三套 TUN 方案对比

整理日期：2026-11-30，2026-12-03 第二轮：按现行代码重新通读三套（WSL 为 2026-11-28 修订 `54c83b0`），每套由一个代理提改进，再由另一个代理逐条反驳。对象是 [Docker TUN](DOCKER_TUN/README.md)、[WSL 全流量代理](WSL_TUN/README.md) 和 [VPS 用户级 TUN](VPS_TUN/README.md)（便携包 `scripts/xq-user-tun`）。历史方案 `VPS_TUN/scripts/xq-tun`、`xq-user-proxy` 只作参考。结论来自通读三套代码、测试和文档；第二轮时只有 Docker 方案在本机运行。2026-12-03 起 WSL 方案也已安装在一台 WSL 机器上（见文末“WSL 机器上的印证记录”），VPS 方案没有在这里执行过。

## 选哪一套

- **Docker TUN**：一整个开发环境都要走代理，环境可以放进容器。隔离靠容器自己的网络命名空间，宿主不受影响，普通公网 UDP 也走代理。公网客户端连不进容器，要先登录宿主，或走地址在直连网段内的局域网或 VPN。
- **WSL 全局**：WSL 里的一切都走 Windows 上的 Karing，需要随时开关，重启后默认关闭。
- **VPS 单用户**：多人共用的宿主机，只让一个账号走代理，root、sshd 和其他账号不变。

## 对比

| | Docker TUN | WSL 全局 | VPS 单用户 |
| --- | --- | --- | --- |
| 接管谁 | 容器内所有用户 | 发行版主网络命名空间内除核心专用账号外的所有用户；容器和其他命名空间不经 TUN。WSL 虚拟机里的其他发行版共用这个命名空间，也会被接管（未验证）；与核心 UID 号相同的进程按核心对待 | 宿主上一个 UID 的全部会话 |
| 怎样选流量 | `ip rule` 110，无选择器，查表 `2022` | `ip rule` 18402，`iif lo`（本机发出的流量），查表 `20260`；端口 53 先由 18388/18389 处理 | nft 按 socket UID 和目标用户连接的 ct mark 打 fwmark（内核代发的 RST、ICMP 跟随所属连接），规则 18410 查表 `20261` |
| 核心怎样不绕回自己 | 按目的地址：私网段（100–104）查主表；上游在直连段之外时再加上游 `/32`（99），本机上游在直连段内，没有 99 | 按身份：核心 UID（18401）查主表 | 核心是 root，本来就不被选中 |
| 防直连 | 路由一层：表内 `unreachable` 常驻。绑定网卡的 socket 走内核的同链路回退，只靠网桥上没人应答 ARP 挡住（2026-12-03 实测） | 两层：表内黑洞常驻，加 nft `output` 默认丢弃 | nft 守卫丢弃；表内黑洞要靠 nft 打标才走得到 |
| nft 规则集被清空 | 不受影响，没有用 nft | 未绑定网卡的公网连接，核心在时仍进 TUN，核心停后止于黑洞；发往非本地解析器的 53 端口经 18388/18389 仍进 TUN 或黑洞；发往 WSL 本地 resolver 的 DNS 直连；绑定网卡的程序可直达同网段主机；核心 UID 可直达任意地址 | 目标用户的新连接和 DNS 直连，直到执行 `xq_proxyon` 重建；`xq_proxystatus` 只能发现，没有定时检查 |
| 局域网 | 私网段直连 | 私网段直连（2026-11-28 起，此前全部交给 Karing），端口 53 除外 | 私网段直连 |
| 从外面连进来 | 局域网和宿主可以；公网客户端不通：入站包在反向路径校验处被丢弃（`rp_filter=1`，选路查询已证实），放宽后回复也会进 TUN | localhost 转发可用；Windows 发起的访问 2026-11-29 实测可用；直连段以外的对端，回包进 TUN | 系统 sshd 不受影响（推断，未实测）；目标用户自己的服务，公网客户端不通，局域网可以 |
| DNS | 公网 DNS 原样进 TUN，核心接管后走 DoH；不改写、无映射要清 | DNAT 到 `127.0.0.1:40`，独立 conntrack zone | 本机地址的查询 DNAT 到 `127.0.0.1:40`，公网 DNS 原样进 TUN |
| 公网 UDP | 经 SOCKS5 UDP | 经 SOCKS5 UDP | 阻断：进 TUN 后由核心的规则拒绝（出站只配 TCP），核心停止时进黑洞 |
| IPv6 | 在容器内禁用 | 公网 IPv6 由规则和 nft 阻断；私网、链路本地、多播直连（2026-11-28 起） | 只对目标用户阻断公网 IPv6；ULA、链路本地、多播直连 |
| 核心退出 | 一律原地重启，间隔最长 30 秒，会话不断；期间公网被拒。只按进程是否存在判断，卡住的核心不会被重启。sshd 退出或配置写坏同样不结束容器（2026-12-03 起） | 异常退出由 systemd 重启；正常退出（如 SIGTERM）或短时间内失败 5 次后停住，要 `xq_proxyon`；期间公网被拒。开启失败后自动重启的核心会挂上路由，但不算开启完成，`status` 返回 1 | `Restart=on-failure`，间隔 2 秒，60 秒内 5 次后停住；每次重启都要通过 `prepare` 和 `attach` |
| 开关和状态 | 没有开关，停容器就是关；`HEALTHCHECK` 每 60 秒做一次本机检查（只报告），另有核心加载记录 | ON/OFF 控制器、状态文件、锁 | ON/OFF 控制器、状态文件、锁 |
| 重启之后 | 自动开启 | 默认 OFF | 默认 OFF |
| 已部署机器的升级 | `upgrade.sh`，失败自动放回 | `upgrade.py`，失败自动恢复，可续作 | 没有工具，手工替换 |
| 真实内核测试 | `docker-cycle.sh`，完整容器；不覆盖绑定网卡的绕行 | `netns-check.py`（替身核心和 Karing），`tests/test_upgrade.py --netns`（真实 ip、nft、conntrack） | `netns-check.py` 加 `core-check.py`，三个真实身份、真实核心；当前控制器还没有以 root 重跑（最后一次是 11-24 的 `541771c`） |
| 代码规模 | 约 1300 行（不含测试） | 控制器约 2500 行，另有安装、升级工具 | 控制器约 1300 行，另有安装器 |

## 各自的长处

- **Docker**：防直连不依赖 nft；没有状态文件，每次启动由内核现状推出还差哪些命令，从任何一步中断都能收敛；例外按目的地址而不是身份，核心自己也受约束；`unreachable` 让程序立刻得到“没有路由”，不用等超时；安装以完整验收作为提交点。
- **WSL**：开启之前先与上游握手、让核心校验配置，不通过就不动网络；已经开启时反过来，先恢复防直连再做检查；原地升级登记每个已发布版本，失败、信号、断电都有出路；文档把“宿主上观察过”“只有测试”“没有验证”分开写。
- **VPS**：对核心加载的配置留有记录，改了文件没重启会如实报告；每一步都注入“失败”和“生效后中断”，再证明重复关闭能清理干净；真实核心的测试带反例对照；`xq_proxystatus` 逐个说明默认 DNS 的实际路径。

第二轮（2026-12-03）的整体判断：三套都已是各自用途下合适的设计，没有找到保证不变而明显更简单的方案。
- **Docker**：路由层设计是三套里最好的。剩下的缺口在路由层之下（绑定网卡、核心以 uid 0 运行），加路由规则补不了。
- **WSL**：复杂度来自四个事实：解析器是本地地址，只能靠 nft 改写；绑定网卡的程序能绕过路由，必须有 nft；虚拟机的命名空间由所有发行版共享；默认关闭，需要状态和清理。Docker 四样都没有，所以不能照搬它的简单。
- **VPS**：配置、归属记录、故障注入是三套里最严的。唯一的结构性缺口是一张 nft 表同时承担选流量、防直连和 DNS。

## 已经互相学到的

### Docker

| 学到的 | 来自 | 落在哪里 |
| --- | --- | --- |
| 核对整套规则和防直连路由，而不只看选路。此前删掉防直连路由或多出一条规则，状态仍是全部通过 | VPS、WSL | [policy.py](DOCKER_TUN/policy.py) `audit`，`docker-tun-status` |
| 核心退出后原地重启，每次启动前先补回保护；核心起不来、配置写坏也能 SSH 登录修，只有保护本身装不上才停容器。此前核心一崩溃，容器和全部会话一起结束 | VPS、WSL | [entrypoint.sh](DOCKER_TUN/entrypoint.sh) |
| 核心只留 `NET_ADMIN`、`NET_RAW`，加 `no_new_privs`（WSL 还用专用账号，见待办） | VPS、WSL | entrypoint.sh |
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

### VPS

- 从关闭状态开启时，先用 `sing-box check` 核对配置、与上游做 SOCKS5 握手，不通过就拒绝，网络保持直连（来自 WSL）。
- `check` 按内核改道时的依据（包的源地址和标记）问公网包实际往哪里走（来自 Docker）。此前有别的策略规则或路由先命中时，用户已被阻断，状态仍报“完整”。
- 测试核对 `dist/` 的部署包就是由当前文件打的（来自 WSL 的校验清单）。
- 修正三处：没有 `/etc/resolv.conf` 时无法开启；`on` 丢掉了它最后打印的状态的返回码；控制器开头的说明与规则不符。

规则文本逐字节不变。细节和没有验证的部分见[验证记录](VPS_TUN/VPS-用户级TUN一键部署-验证记录.md)最后一节。

### WSL

没有改文件。四个受管文件的哈希登记在 `SHA256SUMS`、`upgrade.py` 的发布表和 VPS_TUN 的镜像里，改一个字节就是一次新修订，要重走独立审查和宿主验收，所以攒成下面的清单一次做。

## 有意不搬

- **按 UID 选流量、DNS 改写、ON/OFF 控制器** 不进 Docker：容器里没有第二类用户要排除；第二层出站过滤要做，但用 `iptables-legacy` 而不是 nft（见 Docker 待办）；按 UID 选流量会带来“内核代发的包没有 UID”这一整类问题，Docker 的无选择器规则天然没有。把 DNS 改写到 `127.0.0.1:40` 还有一个问题：Docker 给容器设了 `net.ipv4.ip_unprivileged_port_start=0`，普通用户也能绑定 40（2026-11-30 以 uid 1007 实测 TCP、UDP 都成功），核心停着时谁都能占住它来应答 DNS。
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

## 待办

### Docker：需要在宿主机执行

现有容器已在 2026-11-30 用 `upgrade.sh` 升级并通过验收，见 [README 的验收记录](DOCKER_TUN/README.md#验收记录)。同一天又压平重建镜像并换上了新容器。`--rollback`、自动放回、新版 `install.sh`、「换上游」命令和宿主机上的 `--fingerprint` 比对没有在真实 Docker 上跑过。

A 批（见上）已在 2026-12-03 用 `upgrade.sh` 部署并通过验收。`config.py` 的两项防呆和 `status.py` 那条关于 `docker cp` 属主的注释已随 A 批改正。

B 批，等下次重建镜像时一起做（都要在真实容器里跑 `docker-cycle.sh` 验证，`upgrade.sh` 带不进去）：

1. **第二层出站过滤**（来自 WSL、VPS 的 nft 守卫）：在容器里加一条 `iptables-legacy` 出站链，放行 `lo`、TUN、直连网段和上游 `/32`，其余丢弃。它确定性地堵住“绑定网卡走同链路回退”这条路；现在只靠网桥上没人应答 ARP，换成 macvlan 或 ipvlan 网络，或者宿主机开了 proxy ARP，就会真的泄漏。
   - 宿主机已加载所需模块（`ip_tables`、`iptable_filter`），镜像缺 `iptables` 包。可以先在运行中的容器里 `apt-get install iptables`（经 TUN 下载），再按 README 重建镜像；Dockerfile 的检查加上 `test -x /usr/sbin/iptables-legacy`。
   - 由 `policy.py` 按同一份 `DIRECT_CIDRS` 生成链，用 `iptables-legacy-restore --noflush` 一次装好，用 `iptables-legacy-save` 核对；装不上时按“配置不可用”处理（防护和 SSH 照常，核心不启动），不能让容器退出。
   - 不要加匹配 IP 选项的 u32 规则：它要宿主机再加载 `xt_u32`，而源路由包本来就会被宿主机丢掉。
   - 用 DROP 不用 REJECT（免得再加载模块），代价是绑定网卡的 TCP 连接会等到超时，要写进文档。容器里的 root 仍能清掉这条链，和路由层一样，健康检查以 root 运行时会报告。
2. **核心改用专用 UID**（来自 WSL）：现在核心是 uid 0，能改写属于 root 的 `policy.py`、入口和 `/etc/passwd`，收窄能力挡不住。镜像里建系统账号，固定 UID 号；`setpriv --reuid/--regid/--clear-groups`，`net_admin`、`net_raw` 同时放进 inheritable 和 ambient；`docker-cycle.sh` 按数字断言核心的 UID。可以同时试去掉 `NET_RAW`。

以下两项优先级低，随下次发新版顺手做：

- 入口的一句日志不准：sshd 启动后不到 10 秒就因配置写坏而退出时（例如刚启动就改错配置并重载），日志说的是“端口被占或地址绑不上？”。下一次重试时 `sshd -t` 会报出真正的原因，所以只误导几秒。2026-12-03 的宿主机测试日志里能看到这一行。

- `prepare-core.sh` 的 curl 加 `--disable --proto '=https' --proto-redir '=https'`。只影响新机器首次下载；归档的 SHA-256 已固定，收益小。

评估过、不用做的：

- 健康检查顺带握手上游、配置改为从宿主机挂载、按上游网卡类型给警告（改成上面「已知限制」里的一句说明）：理由见「有意不搬」。
- `config.py` 拒绝 `auto_redirect: true`：`sing-box check` 要求它与 `auto_route` 同开，而 `config.py` 已拒绝 `auto_route`，启动前两道检查都会跑。
- `policy.py wait` 识别僵尸进程：核心是入口 bash 的子进程，bash 等待前台命令时就会回收它，`os.kill(pid, 0)` 随即报错。用同样的 bash 结构和真实的 `policy.py wait` 测过，核心 0.3 秒后退出，等待共 459 毫秒结束，退出码没有丢（bash 5.1）。

### WSL：迁移清单（到 WSL 机器上执行）

依据 2026-11-28 修订（`54c83b0`）的现行代码，`ctl` 指 `scripts/xq-proxy/xq-proxyctl`，行号是这一版的。都是读代码所得，每条提案都经过另一个代理反驳；要在 WSL 机器上实现、测试、验收。括号里的“原第 N 条”是 11-30 那份清单的编号。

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
5. **`check` 命令**（原第 9 条，来自 VPS）：只有开启且健康才返回 0；1 表示已开启但流量被阻断，是安全的；2 表示防护缺失，可能直连。“规则被改动”不一定会直连，单独说明。锁被别的命令占着时算跳过，不算失败。
6. **快捷函数的返回码**（原第 2 条余下部分）：`xq_proxyon` 在控制器成功后只打印出口查询结果，不让它决定返回码（`proxy.bash:25-27`）。`xq_proxyoff` 每次直连查询第三方网站（`proxy.bash:35-38`），这是 11-28 修订有意保留的，去不去掉由你定。
7. **核心退出后一律重启**（原第 10 条一部分，来自 Docker）：`xq-proxy.service` 改 `Restart=always`，加 `RestartSteps=`、`RestartMaxDelaySec=`（要 systemd 254 以上）和 `StartLimitIntervalSec=0`；保留 `ConditionPathExists`，关闭删掉标记后不会再起。systemd 的重启计数不会因运行稳定而清零，和 Docker 的“运行 60 秒后重置间隔”不完全一样。
8. **修复式开启先校验再写配置**（原第 6 条）：在 `preflight`（`ctl:1774`）之后、`atomic(CONF, …)`（`ctl:1776`）之前调用 `check_candidate_config(s)`，去掉事后的检查（`ctl:1777-1779`）。
9. **核心账号 UID 变化后的孤儿规则**（原第 7 条，比原来写的更容易触发）：重复开启时，新 UID 在握手（`ctl:1774`）和 `install_routes`（`ctl:1786`）之前就写进记录（`ctl:1771`）。握手一失败就留下旧 UID 的 18401，此后 `owned_rule`（`ctl:1974-1977`）不认它：开启被拒，关闭悄悄留下它。最省事的修法是新 UID 在 `install_routes` 成功之后再写，约 5 行。
10. **`state.json` 存在但读不出**（原第 3 条）：关闭和 `boot-off` 把它改名为 `state.json.unreadable-<UTC>`，再用常量、`pwd.getpwnam('xq-proxy')`（要处理账号不存在）和 `gateway()` 推出需要的值。文件不存在时维持现状：没有记录时，连接跟踪区里的条目不算本功能的（`zone_conflict`，`ctl:719-729`）。
11. **测试**（原第 11 条）：把 `interrupt_at()`（`test_dns_reliability.py:2400-2540`）推广为对开启、重复开启（UID 或网关变化）、关闭里的每一次 `run()` 分别注入“失败”和“生效后中断”。断言关闭能收敛，状态不在有残留时报干净，下一次干净开启不被自己的残留挡住（第 9 条就属于这类）。README 写明测试要 Python 3.11 以上。
12. 小处（原第 10、12 条余下）：`state.json` 缺 `uid` 时只报 `'uid'`；`upgrade.py` 打印的验收第 5 步在 OFF 之后重启，证明不了复位；`--rollback` 没有信号保护；`netns-check.py` 比较整个 `stat` 结果；`install.py` 在输出为空时抛未处理的异常；关闭完成时记下清掉了什么。

**可选**

- 去掉 18400、18401 两条规则，让核心按目的地址经直连段规则到 Karing（来自 Docker）：从根上消除第 9 条，也关掉“nft 清空后，UID 999 的任何进程可直达任意地址”。只用“网关在直连段外就拒绝开启”这种严格做法，不要加主机 `/32` 规则，否则会把同类孤儿问题带回来。代价比看上去大：`netns-check.py` 的主拓扑把 Windows 主机放在直连段外，要整体重做。
- 删掉 11-28 之前的迁移代码（旧 TUN 解析器迁移、DNS 入口从 1053 搬到 40），约 200–300 行。`install.py` 和 `upgrade.py` 都只从干净状态安装，这些代码已走不到。行为不变，单独做一个修订。
- 只报告的定时检查（来自 Docker 的 `HEALTHCHECK`）：依赖第 5 条的 `check`；锁被占时算跳过；排在 `xq-proxy-boot.service` 之后。
- 真实核心的命名空间测试（来自 VPS 的 `core-check.py`）：真实配置的 DoH 要换成测试用上游，而控制器把任何与 `config(s)` 的差异报为漂移，要先想好怎么替换。

**评估后不做**：黑洞改成 `unreachable`（黑洞返回的 EINVAL 是独有的诊断信号）；改用 sing-box 的 `auto_route`、`strict_route`；去掉 DNS 改写（本地解析器只能这样接管）；Docker 那条没有选择器的终结规则（会接管其他命名空间）；Docker 的整套规则归属审计；`attach` 在每次核心启动时补装防护；去掉 `state.json`；上游失效时自动关闭；把核心的 UDP 限到单个端口。

### VPS：迁移清单（到 VPS 上执行）

现状：VPS 主机仍在跑 11-25 的控制器 `77813af`。2026-11-30 的改动（开启前校验配置与握手、`path_fault` 选路核对、没有 `resolv.conf` 也能开启、`on()` 的返回码、部署包测试）只做了离线测试（134 + 16 个通过），没有部署；最近一次 root 三身份验收是 11-24 的 `541771c`。`ctl` 指仓库里现在的 `scripts/xq-user-tun/xq-user-proxyctl`。括号里的“原第 N 条”是 11-30 那份清单的编号。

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

- 升级工具（原第 3 条，来自 WSL 的 `upgrade.py`）：`install.py --upgrade`，只在干净的关闭状态运行，备份、校验、失败自动恢复。摘要表要从实际部署的 `77813af` 开始，用可重现的 `dist/` 从 git 重建。做第 4 条时最好一起做，否则从干净关闭手工换控制器更省事。
- `set-upstream IP PORT` 命令（原第 3 条）：校验、生成、`sing-box check`、握手都通过后再写两份文件。权限和其他命令一样（`SUDO_UID` 为 0 或目标用户）；开启状态下在已持有的锁里走修复逻辑，不要再调用会重新取锁的 `on()`。
- 只报告的定时检查（原第 9 条，来自 Docker 的 `HEALTHCHECK`）：第 1 条做完以后，nft 表丢失意味着“仍经代理，只有本机解析器的 DNS 直连”，价值比原来低，到时再定。要做的话由 `on`、`off` 启停，不挂在核心单元上，并写一个目标用户的 shell 能显示的标记文件。
- 公网 UDP 作为安装选项（原第 7 条）：VPS 用的是同一个上游 `192.168.5.34:4066`，Docker 已实测它的 UDP 可用。默认关闭，53 端口接管规则放最前；`core-check.py` 断言 UDP 往返和“核心停止时不直出”。

**评估后不做**：
- systemd 的 `IPAddressDeny`/`IPAddressAllow` 或 `RestrictNetworkInterfaces` 加在目标用户的 slice 上：经 TUN 出去的包目的地址也是公网，按地址区分不了；按网卡限制又会挡住直连局域网。
- 完全用 `uidrange` 取代 nft 打标：内核代发的包没有 UID。
- 只靠路由挡住绑定网卡的 socket：内核会回退到同链路。
- 给 nftables.service 加 drop-in，在它之后重新执行开启。
- 照搬 Docker 的“没有状态文件”。
- `state.json` 损坏的恢复路径、控制锁的等待上限。
- `DynamicUser=`；不限次数的重启。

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
- **本机部署与实测**：`upgrade.py --check` → `--install` → OFF 态 `host-accept.py`（12 PASS） → `--rollback` 真实宿主回滚演练 → 再次 `--install` → 交互式 `xq_proxyon`（重复开启 MainPID 不变） → `systemctl kill -s KILL` 自动自愈恢复 → `xq_proxyoff` 后确认不自启 → 再次 `xq_proxyon` → ON 态 `host-accept.py` **21 PASS / 0 FAIL / 0 UNVERIFIED**（`203.0.113.1` 公网假 ping 已消除）；17:58 用户在 ON 状态下 `wsl --shutdown` 冷启动，新版 `boot-off`（`controller 6b45c3c2b2e1`）复位为 OFF，再 ON 健康。WSL 迁移清单中除归入“可选（修订 B）”的三项（真实 sing-box 隔离测试、定时只读检查、删除历史迁移代码）外已全部闭环。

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

同日 Docker TUN 修了两处边界：`status.py` 的 SOCKS5 握手应答循环读满，`entrypoint.sh` 以改名方式写 `/run/docker-tun.loaded`（离线 5 套件通过，未部署到容器）。
