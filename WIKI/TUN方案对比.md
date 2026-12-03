# 三套 TUN 方案对比

整理日期：2026-11-30。对象是 [Docker TUN](DOCKER_TUN/README.md)、[WSL 全流量代理](WSL_TUN/README.md)（按 2026-11-27 修订通读；2026-11-28 修订 `54c83b0` 在整理后合入，下文只对照改了与它直接矛盾的地方，没有重新通读）和 [VPS 用户级 TUN](VPS_TUN/README.md)（便携包 `scripts/xq-user-tun`）。历史方案 `VPS_TUN/scripts/xq-tun`、`xq-user-proxy` 只作参考。结论来自通读三套代码、测试和文档；只有 Docker 方案在本机运行，另外两套没有在这里执行过。

## 选哪一套

- **Docker TUN**：一整个开发环境都要走代理，环境可以放进容器。隔离靠容器自己的网络命名空间，宿主不受影响，普通公网 UDP 也走代理。公网客户端连不进容器，要先登录宿主，或走地址在直连网段内的局域网或 VPN。
- **WSL 全局**：WSL 里的一切都走 Windows 上的 Karing，需要随时开关，重启后默认关闭。
- **VPS 单用户**：多人共用的宿主机，只让一个账号走代理，root、sshd 和其他账号不变。

## 对比

| | Docker TUN | WSL 全局 | VPS 单用户 |
| --- | --- | --- | --- |
| 接管谁 | 容器内所有用户 | 发行版主网络命名空间内除核心专用账号外的所有用户；容器和其他命名空间不经 TUN | 宿主上一个 UID 的全部会话 |
| 怎样选流量 | `ip rule` 110，无选择器，查表 `2022` | `ip rule` 18402，`iif lo`（本机发出的流量），查表 `20260`；端口 53 先由 18388/18389 处理 | nft 按 socket UID 打 fwmark，规则 18410 查表 `20261` |
| 核心怎样不绕回自己 | 按目的地址：上游 `/32`（99）和私网段（100–104）查主表 | 按身份：核心 UID（18401）查主表 | 核心是 root，本来就不被选中 |
| 防直连 | 路由一层：表内 `unreachable` 常驻 | 两层：表内黑洞常驻，加 nft `output` 默认丢弃 | nft 守卫丢弃；表内黑洞要靠 nft 打标才走得到 |
| nft 规则集被清空 | 不受影响，没有用 nft | 未绑定网卡的公网连接，核心在时仍进 TUN，核心停后止于黑洞；发往 WSL 本地 resolver 的 DNS 直连，绑定网卡的程序可直达同网段主机 | 目标用户的新连接和 DNS 直连，直到执行 `xq_proxyon` 重建；`xq_proxystatus` 只能发现，没有定时检查 |
| 局域网 | 私网段直连 | 私网段直连（2026-11-28 起，此前全部交给 Karing），端口 53 除外 | 私网段直连 |
| 从外面连进来 | 局域网和宿主可以；公网客户端不通：入站包在反向路径校验处被丢弃（`rp_filter=1`，选路查询已证实），放宽后回复也会进 TUN | localhost 转发可用；2026-11-28 修订放行 Windows 发起连接的回包 | 系统 sshd 不受影响（推断，未实测）；目标用户自己的服务，公网客户端不通，局域网可以 |
| DNS | 公网 DNS 原样进 TUN，核心接管后走 DoH；不改写、无映射要清 | DNAT 到 `127.0.0.1:40`，独立 conntrack zone | 本机地址的查询 DNAT 到 `127.0.0.1:40`，公网 DNS 原样进 TUN |
| 公网 UDP | 经 SOCKS5 UDP | 经 SOCKS5 UDP | 阻断 |
| IPv6 | 在容器内禁用 | 公网 IPv6 由规则和 nft 阻断；私网、链路本地、多播直连（2026-11-28 起） | 只对目标用户阻断公网 IPv6；ULA、链路本地、多播直连 |
| 核心退出 | 一律原地重启，间隔最长 30 秒，会话不断；期间公网被拒 | 异常退出由 systemd 重启；正常退出（如 SIGTERM）或短时间内失败 5 次后停住，要 `xq_proxyon`；期间公网被拒 | 同 WSL |
| 开关和状态 | 没有；停容器就是关 | ON/OFF 控制器、状态文件、锁 | ON/OFF 控制器、状态文件、锁 |
| 重启之后 | 自动开启 | 默认 OFF | 默认 OFF |
| 已部署机器的升级 | `upgrade.sh`，失败自动放回 | `upgrade.py`，失败自动恢复，可续作 | 没有工具，手工替换 |
| 真实内核测试 | `docker-cycle.sh`，完整容器 | `netns-check.py`，不含真实核心 | `netns-check.py` 加 `core-check.py`，三个真实身份、真实核心 |
| 代码规模 | 约 1200 行（不含测试） | 控制器约 2500 行，另有安装、升级工具 | 控制器约 1300 行，另有安装器 |

## 各自的长处

- **Docker**：防直连不依赖 nft；没有状态文件，每次启动由内核现状推出还差哪些命令，从任何一步中断都能收敛；例外按目的地址而不是身份，核心自己也受约束；`unreachable` 让程序立刻得到“没有路由”，不用等超时；安装以完整验收作为提交点。
- **WSL**：开启之前先与上游握手、让核心校验配置，不通过就不动网络；已经开启时反过来，先恢复防直连再做检查；原地升级登记每个已发布版本，失败、信号、断电都有出路；文档把“宿主上观察过”“只有测试”“没有验证”分开写。
- **VPS**：对核心加载的配置留有记录，改了文件没重启会如实报告；每一步都注入“失败”和“生效后中断”，再证明重复关闭能清理干净；真实核心的测试带反例对照；`xq_proxystatus` 逐个说明默认 DNS 的实际路径。

## 这次已经互相学到的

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

- **nft 守卫、按 UID 选流量、DNS 改写、ON/OFF 控制器** 不进 Docker：容器里没有 nft，也没有第二类用户要排除；按 UID 选流量会带来“内核代发的包没有 UID”这一整类问题，Docker 的无选择器规则天然没有。把 DNS 改写到 `127.0.0.1:40` 还有一个问题：Docker 给容器设了 `net.ipv4.ip_unprivileged_port_start=0`，普通用户也能绑定 40（2026-11-30 以 uid 1007 实测 TCP、UDP 都成功），核心停着时谁都能占住它来应答 DNS。
- **上游握手失败就拒绝启动** 不进 Docker：容器已经在跑，上游坏了更要能登录进去修。
- **无选择器的终结规则、开机自动开启** 不进 VPS：会接管 root 和其他账号；默认 OFF 是远程机器最后的退路。
- **没有归属记录就拒绝清理（VPS 的做法）** 不进 WSL：WSL 的内核状态可能比发行版活得久，`boot-off` 必须能在没有记录时清理。
- **只放 TUN 的独立命名空间（xq-tun）** 不进任何一套：核心要 `SYS_ADMIN`，容器会失去 SSH 和局域网直连。

## 待办

### Docker：需要在宿主机执行

现有容器已在 2026-11-30 用 `upgrade.sh` 升级并通过验收，见 [README 的验收记录](DOCKER_TUN/README.md#验收记录)。同一天又压平重建镜像并换上了新容器。`--rollback`、自动放回、新版 `install.sh`、「换上游」命令和宿主机上的 `--fingerprint` 比对没有在真实 Docker 上跑过。

之后可做：核心改用专用 UID（来自 WSL）。现在核心仍是 uid 0，能改写属于 root 的 `policy.py`，收窄能力挡不住这一点。做法是 `setpriv --reuid/--regid/--clear-groups`，`net_admin`、`net_raw` 同时放进 inheritable 和 ambient，配置对它可读，`docker-cycle.sh` 断言核心的 UID 不是 0。要在真实容器里验证，所以没有和这一批一起做。

以下几项优先级低，等下次发新版时一起做，不值得单独升级和重建镜像：

- `config.py` 再拒绝两种 `sing-box check` 也放过的手改：`dns.servers` 为空数组，删掉 icmp 的 reject 规则（2026-11-30 实测两道检查都通过）。漏过之后的表现没有测；按路由规则推断不会直连，属于防呆。
- `prepare-core.sh` 的 curl 加 `--disable --proto '=https' --proto-redir '=https'`。只影响新机器首次下载；归档的 SHA-256 已固定，收益小。
- `status.py` 里 `files_status` 的说明写着“`docker cp` 会保留宿主机上的属主”，不对：本机 2026-11-29 在宿主机直接 `docker cp` 放入的入口脚本，在容器里属于 root。只是注释，单独改会让部署文件的指纹与仓库不一致，所以随下次改部署文件时一起改。README 和 `upgrade.sh` 里的同一说法已在 2026-12-03 改正。

评估过、不用做的：

- `config.py` 拒绝 `auto_redirect: true`：`sing-box check` 要求它与 `auto_route` 同开，而 `config.py` 已拒绝 `auto_route`，启动前两道检查都会跑。
- `policy.py wait` 识别僵尸进程：核心是入口 bash 的子进程，bash 等待前台命令时就会回收它，`os.kill(pid, 0)` 随即报错。用同样的 bash 结构和真实的 `policy.py wait` 测过，核心 0.3 秒后退出，等待共 459 毫秒结束，退出码没有丢（bash 5.1）。

### WSL：下一修订清单

按价值排列，行号为 2026-11-27 修订。都是静态阅读所得，没有复现。对照 2026-11-28 修订（只看代码，行号已变）：

- **已解决**：第 2 条的 OFF 部分（出口查不到不再算 OFF 失败，并多试一个站点），第 10 条的网络命名空间检查。ON 的返回码仍取决于出口查询。
- **仍在**：第 1、3、4、5、6、8、9 条，第 10 条的 `Restart=on-failure`。
- **没有复核**：第 7、11、12 条，以及第 10 条的 OFF 记录。


1. **OFF 可能假成功**（`xq-proxyctl:475`）：`guard_loaded()` 把 `nft` 的任何失败都当成“表不存在”。OFF 期间 `nft` 一直失败时，它跳过删表、报告已关闭并返回 0，内核里的表仍拒绝出站。改为 `nft -j list tables` 成功后再找表，`off_residue` 的规则列表同理（1706）。
2. **快捷函数的返回码**（`proxy.bash:26,36`）：开关成功后，返回码被公网出口查询覆盖。第三方站点不可用时 `xq_proxyon && claude` 不执行，`xq_proxyoff` 报失败，而且每次关闭都会直连访问该站点。返回码应只跟控制器走，OFF 不查询。
3. **状态文件损坏时没有出路**（`xq-proxyctl:191`）：`state.json` 不是 JSON 时 `on`、`off`、`status`、`boot-off` 全部失败。OFF 应把坏文件改名后按内核对象清理。
4. **命令超时**（`xq-proxyctl:169`）：35 秒超时抛出的异常很多调用点没有捕获，`status` 整体崩溃，OFF 在清理之后误报失败。应转成该检查项的异常。
5. 干净 OFF 的预检只握手：Karing 在监听但节点不通时，开启后整个发行版断网。可以在握手之后再经它连一次 DoH 端点，完成 TLS 验证（Docker 的安装器就验证 HTTPS）。
6. 修复式开启先替换配置、后校验（1441–1445）：新配置被拒绝时，磁盘上留下的是坏配置，核心此后崩溃就起不来。应先校验。
7. 核心账号的 UID 变化后、规则替换前中断（1437、1452、1085），优先级 18401 会一直被当成“别人的规则”，ON 再也进不去。
8. `status` 没有问内核实际选路：优先级数字小于 18400 的外来规则先命中时，流量已被守卫拒绝，状态仍报正常。应以非核心 UID 问一次 `ip -4 route get 1.1.1.1`（Docker 和 VPS 都这样做）。
9. 增加 `check` 命令：只有 ON 且健康才返回 0。现在 `status` 在 OFF 时也返回 0，不能当门禁用。
10. 控制器拒绝在别的网络命名空间里执行；OFF 完成时记下清掉了什么；核心单元 `Restart=always`，否则 `pkill` 之后不会再起。
11. 测试：逐步失败注入（VPS 的做法，第 7 条就属于它能发现的一类），真实核心的命名空间测试，`config()` 和 `upgrade.py` 里重复常量的断言。测试要 Python 3.11 以上，文档没有写。
12. 小处：`state.json` 缺 `uid` 时开启只报 `'uid'`（1373–1381）；`upgrade.py:1160` 打印的验收第 5 步在 OFF 之后重启，证明不了复位，要先 `xq_proxyon`；`--rollback` 没有信号保护（1515）；`netns-check.py:456` 比较整个 `stat` 结果，应只比设备号和 inode；`install.py:565` 在输出为空时抛未处理的异常；1174 行的注释与实测不符。

### VPS：要真实内核或宿主验收

1. **不依赖 nft 的第二层**：这是三套里最大的差距。在表 `20261` 加直连网段的 `throw` 路由，再加一条 `pref 18411 uidrange UID-UID lookup 20261`；规则 18410 必须保留，因为改道时内核按 UID 0 查找。只阻断的形态要同时补 `oifname "xq-utun" drop`，否则它会变成转发。发往 `127.0.0.53` 的 DNS 由系统服务代发，这一层管不到。
2. `settings.json` 写坏或账号改名之后 `off` 也拒绝执行：应允许 `off` 从可信的状态记录取 UID。
3. 随包提供升级工具和 `set-upstream`（现在要手工同时改两份 JSON）。
4. 核心单元 `Restart=always`；记录核心二进制的摘要；开关和修复写 journal；控制锁等待设上限；用不同的退出码区分“可能正在直连”。
5. 安装器在写系统文件之前检查 `~/.bashrc`，现在符号链接会让安装停在半路。
6. 与 WSL 2–5 条相同的问题：`xq_proxyon` 的返回码取决于单一出口站点（这是 VPS 唯一的端到端检查，应保留，但多试一个站点、用不同的返回码）；`state.json` 损坏时 `on`、`off` 没有出路；命令超时（`TimeoutExpired`）没有转成检查项的异常；从关闭状态开启的预检也只握手，可在握手之后经上游对 `1.1.1.1:443` 完成一次 TLS 验证。
7. 公网 UDP：Docker 已用 STUN 证实上游能转发。nft 不变，要改核心模板、`check_config`（去掉 `network: tcp`，拒绝规则只留 icmp）和 `xq_proxystatus` 里写死的“仅 TCP”“普通 UDP 被阻断”；做成安装选项，真实核心测试补 UDP 往返和核心停止时不直出。只对主动出站有用，目标用户自己的 UDP 服务仍不通。
8. 核心改用专用 UID：单元的 `User=` 加 `AmbientCapabilities=`，`prepare`、`attach` 加 `+` 前缀，`CORE_UID` 和 `sing-box.json` 的读权限一起改。
9. 只报告的定时检查（来自 Docker 的 `HEALTHCHECK`）：开启期间定时执行 `xq-user-proxyctl check`，连续两次失败才写 journal 并在目标用户的 shell 里提示；不自动关闭，也不自动恢复。是否要做由你决定。
