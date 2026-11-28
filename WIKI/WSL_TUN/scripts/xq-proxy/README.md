# WSL 全流量代理脚本说明

本目录是 [WSL 从零复现指南](../../WSL-从零复现指南.md) 使用的全部程序副本，对应 WSL 中的 `xq-proxy.service`，作用于当前 WSL 网络命名空间中的全部普通程序。它与 VPS 方案中的用户级 `xq-user-proxy`、独立命名空间 `xq-tun` 不同，不能混用服务或控制器。

本目录是 **2026-11-27 修订**：2026-11-28 02:18:37 用 `upgrade.py` 部署到原机器，当天 03:23 完成验收，见 [部署记录](../../WSL-全流量代理部署记录.md) 的“2026-11-28 部署与验收”。原机器此前运行 2026-11-14 20:01 部署的本地 DNS 接管版本，已被替换；2026-11-15 修订从未部署，已被本修订取代：

| 版本 | 文件 | SHA256 | 状态 |
| --- | --- | --- | --- |
| 2026-11-27 修订（本目录） | `xq-proxyctl` | `13d565953691edf55f28845e2d86b415f7b9db5cfc37bc9631aa9bfadeb6be5e` | 原机器 2026-11-28 02:18:37 起运行，验收通过 |
| 2026-11-27 修订（本目录） | `xq-proxy.service` | `bb58a34dfd8f4df94b5624baf4b4ef5ace20f92ff71964f5de992a404a3b97e0` | 原机器 2026-11-28 02:18:37 起运行；比 2026-11-14 多 `CAP_NET_BIND_SERVICE` |
| 2026-11-27 修订（本目录） | `xq-proxy-boot.service`、`proxy.bash` | 与 2026-11-14 相同 | 不变，升级时没有替换 |
| 2026-11-15 修订 | `xq-proxyctl` | `73c988924fb669fa28512e2b0153d7e996c5a3708105dbc4311ae8ace282e1f3` | 从未部署，已被取代；其余三个文件与 2026-11-14 相同 |
| 2026-11-14 | `/usr/local/sbin/xq-proxyctl` | `6bf4c30a0fd4e5bb42d519aa7ddf586a09ebd1fe2ed65eec55d8b6a136880708` | 原机器 2026-11-14 20:01 至 2026-11-28 02:18:37 运行，已被替换；旧文件在升级备份中（见“升级已有安装”） |
| 2026-11-14 | `/etc/systemd/system/xq-proxy.service` | `c1d5352ada541ee0eccfbe8381181e83c451b5f3cf44c3788ceb0573ce412a37` | 同上，不单独启用 |
| 2026-11-14 | `/etc/systemd/system/xq-proxy-boot.service` | `5c71563b0b722546bc3995f06f345c02d6d311565233ed39368d97e1be3560e4` | 与 2026-11-27 修订相同，原机器仍在用，唯一启用的单元 |
| 2026-11-14 | `~/.config/xq/proxy.bash` | `7497fe2cdac850694e68e4b23867b87223638bf9c46433db33c58f6ba5928799` | 与 2026-11-27 修订相同，原机器仍在用，由 `.bashrc` 加载 |

`upgrade.py`、`install.py`、测试和文档的 SHA256 见 [SHA256SUMS](../../SHA256SUMS)。

相对 2026-11-14 版本（原机器升级前运行的版本），本修订包含 2026-11-15 的两处改动：

- 从干净的 OFF 开启时，先完成只读检查、resolver 预检、Karing 握手和核心配置校验，全部通过后才改动网络；任一步失败都保持原样。
- 只有迁移旧版 TUN resolver 时才依赖原 DNS 备份；失效的旧备份不再阻塞 ON、重复 ON、OFF 和 `boot-off`。

以及 2026-11-27 的改动，多数移植自 VPS 用户级 TUN 方案 [xq-user-tun](../../../VPS_TUN/scripts/xq-user-tun/README.md)（`541771c`、`e0d3d24`、`62017f3`、`f720a10`、`77813af`、`09ed7b4`、`048f582`）：

- DNS 入口从 `127.0.0.1:1053` 改为特权端口 `127.0.0.1:40`，`xq-proxy.service` 增加 `CAP_NET_BIND_SERVICE`；入口监听按核心的 MainPID 和 UID 判定；旧入口的映射在只阻断规则下删除后迁移。见“DNS 接管”。
- 防直连规则新增 `core_mark` 链，核心连接上没有 socket 的收尾包只能按标记发往 Karing；非核心的 IPv4 TCP/UDP 53 包（含没有 socket 的）都进 DNS zone；入口回包只认核心的 socket。见“防直连规则”。
- 路由表 `20260` 常驻 IPv4 黑洞；`attach` 等 TUN 地址正确且启用、关闭 TUN 的 IPv6，不再清空路由表；OFF 只删本功能的规则和路由。见“路由”。
- 修复式开启先装只阻断规则再检查；核心健康时修复不重启它；记录规则来源，升级后能识别旧规则；OFF 不再停止 `xq-proxy-boot.service`，`boot-off` 只在系统启动过程中复位；OFF 中断后的 ON 说明原因和出路；完成事件带控制器标识。见“ON 与 OFF 的顺序”。
- conntrack 删除以重新列出为准；zone `20262` 有明确的归属规则，OFF 和干净 ON 清理本功能留下的连接，别人的连接只报告。见“conntrack 清理与 zone 归属”。
- `status` 的退出码和计数、按内核实际加载的规则描述 DNS 接管、按 glibc 的读法判断 resolv.conf；普通用户运行只给一行提示。见“使用”“检查”。
- 控制器、`install.py`、`upgrade.py` 以 `python3 -I` 运行，子进程固定环境、按绝对路径调用；控制锁移到 `/run/xq-proxyctl`，最多等 60 秒。见“控制锁与命令调用”。
- `install.py` 增加新前提的检查，目录规则更严格；新增 `upgrade.py` 供已有安装原地升级。见“首次安装器”“升级已有安装”。

验证状态：2026-11-27 修订经过离线测试、一次性网络命名空间中的测试和四轮独立审查（范围见“测试”），2026-11-28 部署到原机器并通过宿主验收（America/Los_Angeles 时间；经过和数据见 [部署记录](../../WSL-全流量代理部署记录.md) 的“2026-11-28 部署与验收”）：

- 02:18:44 第一次 ON 返回 0、状态健康。部署后只读核对：`127.0.0.1:40` 的 TCP/UDP socket 由核心的 MainPID 以 uid 999 持有，`1053` 没有监听；内核中的防直连规则与状态文件记录的摘要和来源一致（`full`）；表 `20260` 有 TUN 默认路由、IPv4 黑洞和 IPv6 不可达路由；`xq-tun` 只有 `172.30.255.1/30`，IPv6 已关闭。计数见“防直连规则”。
- 03:17:29 重复 ON 没有重启核心（MainPID 不变）；03:17:40 OFF 之后状态为干净的 OFF、退出 0，这是新 OFF 第一次在宿主上运行。
- 03:17:58 再次 ON 之后 `wsl --terminate Ubuntu`：WSL 虚拟机没有随之重启（`boot_id` 不变，测试留下的 `dummy0` 仍在），由此推断 ON 留下的规则和路由在发行版停止期间留在内核中、由 03:18:47 的 `boot-off` 在启动过程中清除（停止期间无法列出，完成日志不论有没有残留都是同一句）；重新进入后不 ON 时状态为干净的 OFF，指南第 9 节的 OFF 联网检查通过。随后 ON、OFF，`xq-proxy-boot.service` 仍为 `active`：OFF 不再停止它。03:20:15 再次 ON，状态健康。
- 第二终端检查由 Claude 在 03:23:13 用新的交互式 bash（`bash -ic`，像新终端一样经 `~/.bashrc` 加载 `proxy.bash`）复现，不是用户执行的：函数已加载、没有 `*_proxy` 变量、`getent ahostsv4 ip.sb` 成功；之后的 `status` 仍为健康的 ON，核心 PID 不变。

宿主上还没有观察过：虚拟机冷启动后的 `boot-off`（这次重启保留了虚拟机）、`eth0` 自己的 IPv6 RS/MLD 计入最后一条 reject、入口回包规则真正丢包、ON 期间从 Windows 经 WSL IP 访问 WSL 内的服务（见“已知限制”）。只由测试覆盖的部分见“测试”。

原机器此前验收过的是 2026-11-14 版本：隔离测试，以及宿主 DNS、HTTPS、重复开关、核心停止和 resolver 重建模拟验收，详见部署记录。2026-11-27 只读核对：原机器四个已安装文件与上表的 2026-11-14 值逐字节相同，只有 `xq-proxy-boot.service` 启用；部署后已有三次完整的发行版启动（2026-11-15 06:21、2026-11-27 16:10 和 19:58），每次 `xq-proxy-boot.service` 都在用户会话之前完成 `boot-off`、复位为 OFF，之后手动 ON 都记录 `on completed: configuration and default DNS healthy`。指南第 9 节要求的 OFF 时联网检查和第二终端检查没有记录，所以只能说“完整启动后 boot-off 复位为 OFF、随后手动 ON 正常，已观察三次”，那一版的重启验收没有完成；新机器仍须完整执行第 9 节。旧版控制器在 ON 时改写 `/etc/resolv.conf`，已被替换；不要用旧归档或 2026-11-13 的迁移包覆盖本目录。

## 文件

| 文件 | 作用 | 安装位置 |
| --- | --- | --- |
| [install.py](install.py) | 首次安装器；`--check` 为只读前置检查，检查和安装都需 `sudo`；安装后保持 OFF；发现已有部署的任何痕迹即拒绝。见“首次安装器” | 不安装，在本目录原地运行 |
| [upgrade.py](upgrade.py) | 已有安装的原地升级：`--check` 只读；`--install` 在干净的 OFF 下备份并原子替换四个受管文件，失败自动恢复；`--rollback` 放回备份。见“升级已有安装” | 不安装，在本目录原地运行；备份在 `/var/backups/xq-proxy-before-upgrade-<UTC>-<8 位十六进制>/` |
| [download-core.py](download-core.py) | 通过指定 Karing 代理下载 sing-box `1.14.4` amd64 包，校验 SHA256 与包信息；不安装 | 下载到 `~/.cache/xq-proxy-deploy/` |
| [xq-proxyctl](xq-proxyctl) | root 控制器：`on`、`off`、`status`，以及只供 systemd 调用的 `attach`、`boot-off` | `/usr/local/sbin/xq-proxyctl`，0755 root:root |
| [xq-proxy.service](xq-proxy.service) | 以 `xq-proxy` 用户运行 sing-box，只给 `CAP_NET_ADMIN`、`CAP_NET_RAW`、`CAP_NET_BIND_SERVICE`；启动后由 `attach` 附加路由并等待 DNS 入口 `127.0.0.1:40` | `/etc/systemd/system/`，不单独开机启动 |
| [xq-proxy-boot.service](xq-proxy-boot.service) | 每次发行版启动执行一次 `boot-off`，默认恢复 OFF | `/etc/systemd/system/`，安装器只启用这一项 |
| [proxy.bash](proxy.bash) | `xq_proxyon`、`xq_proxyoff`、`xq_proxystatus` | `~/.config/xq/proxy.bash`，0644，归该账号，由 `.bashrc` 加载 |
| [check-udp.py](check-udp.py) | 普通 UDP 的 STUN 出口诊断；不修改网络 | 不安装 |
| [test_dns_reliability.py](test_dns_reliability.py) | 控制器离线回归测试：临时文件和模拟命令层，无需 root、不联网 | 不安装 |
| [tests/netns-check.py](tests/netns-check.py) | 数据包与路由级测试：只在新建的一次性网络命名空间中运行；root 运行全部组，rootless 运行不需要第二个真实 UID 的组 | 不安装 |
| [tests/test_upgrade.py](tests/test_upgrade.py) | `upgrade.py` 的离线演练（临时根目录、模拟宿主）；`--netns` 在新建的网络命名空间中对真实的 ip、nft、conntrack 演练 | 不安装 |
| [tests/test_install.py](tests/test_install.py) | `install.py` 写入的离线演练：在临时目录树中重放同账号进程的符号链接竞态 | 不安装 |

首次安装器从本目录读取控制器、两个单元和 `proxy.bash`，并把它们的 SHA256 写入安装清单。已经安装本方案的机器不要再次运行首次安装器，改用 `upgrade.py`。

## 使用

```bash
xq_proxyon
xq_proxystatus
xq_proxyoff
```

明确的控制器入口为：

```bash
sudo /usr/local/sbin/xq-proxyctl on
sudo /usr/local/sbin/xq-proxyctl status
sudo /usr/local/sbin/xq-proxyctl off
```

完整关闭必须使用 `off`。单独停止核心会留下防直连规则和常驻黑洞路由，普通程序不会自动恢复公网直连。`xq-proxy-boot.service` 使用 `boot-off`，每次发行版启动时恢复 OFF；它不会自动开启上次的 ON 状态，系统已在运行时被再次启动也不会改动代理（见“ON 与 OFF 的顺序”）。

三个命令最后都输出状态。退出码：

| 命令 | 0 | 1 |
| --- | --- | --- |
| `status` | ON 且配置完整、默认 DNS 探测成功；或 OFF 且没有本功能残留、zone `20262` 中也没有会让 ON 拒绝的连接 | 其他一切：配置异常、开启尚未完成、残留、zone 中别人的连接、DNS 探测失败、控制器出错 |
| `on` | 之后的 `status` 为 0 | 被拒绝、出错，或之后的 `status` 为 1 |
| `off`、`boot-off` | 之后的 `status` 为 0；本功能已清理干净、只剩 zone 中别人的连接（或 zone 无法列出）时也是 0，并打印警告行 | 出错，或仍有本功能的残留；`boot-off` 在系统已运行时拒绝 |

`xq_proxyon` 和 `xq_proxyoff` 只有在控制器返回 0 时才清理旧代理变量并查询公网出口，否则返回 1；`xq_proxystatus` 原样返回 `status` 的退出码。`status` 也取控制锁，另一个 `on`/`off` 正在执行时最多等 60 秒。

普通用户直接运行控制器时，在读取任何东西之前只打印一行并返回 1，不读状态目录、不写 journal：

```text
$ /usr/local/sbin/xq-proxyctl status
xq-proxy: 需要 root 权限：请用 sudo 执行（sudo /usr/local/sbin/xq-proxyctl on|off|status），或在 Bash 中使用 xq_proxyon、xq_proxyoff、xq_proxystatus
```

2026-11-14、2026-11-15 版本此时打印 `Use sudo …` 后跟 `PermissionError` 回溯，并在 journal 留下 `controller failed`（2026-11-27 在原机器上对 2026-11-14 版本核对，2026-11-15 版本的代码同样如此）。

## DNS 接管

旧实现开启代理时把 `/etc/resolv.conf` 写成 TUN DNS `172.30.255.2`，但 WSL 新建会话可能将其重新链接到 WSL DNS（如 `10.255.255.254`）。后者走 loopback，命中防直连规则中“非 TUN DNS 拒绝”一条，于是核心仍运行、网站却无法解析。这就是原机器 2026-11-14 的断网原因。

当前版本保留 WSL 自动 DNS 和原 resolver 链接：attach 和核心重启不再写该文件，正常 ON/OFF 也不改动它，ON 前后它保持 WSL 原样。原机器在 2026-11-14 版本 ON 期间三次由 WSL 重新创建了 `/etc/resolv.conf` 链接（2026-11-27 16:22:59、20:41:19，以及 2026-11-28 升级之前的 02:17:57，都仍指向 `/mnt/wsl/resolv.conf`），第一次之后 16:23:40 的 `status` 仍为健康（依据链接的修改时间和当时的 `status` 输出）；2026-11-28 发行版重启时 WSL 又在 03:18:57 重建了一次。本修订的 ON 没有改动它：02:18:44 的 ON 之后链接时间仍是 02:17:57，03:19:54 和 03:20:15 的 ON 之后仍是 03:18:57。ON 时：

1. `inet xq_proxy` 表的 `dns_zone_output` 链（`raw` 优先级，早于连接跟踪）先丢弃源为 `127.0.0.1:40`、socket 却不属于核心 UID 的 TCP/UDP 包，再把入口发出的其余包放入专用 conntrack zone `20262`；核心 UID 的包到此返回；其余所有 IPv4 TCP/UDP 53 的包，包括内核替已关闭 socket 发出、没有 socket 属主的收尾包，都放入 zone `20262`；非核心 socket 直接访问 `127.0.0.1:40` 的也放入该 zone。
2. `dns_nat_output` 链只处理 zone `20262` 中非核心连接的原方向：设置标记位 `0x02000000`，目的端口 53 的 DNAT 到 `127.0.0.1:40`（直接访问入口的只设标记）。
3. sing-box 的 `dns-in` 入站（`direct`，TCP/UDP，只监听 `127.0.0.1:40`）把查询交给 DNS 模块，经 Karing SOCKS5 向 `1.1.1.1:443`（TLS 名称 `cloudflare-dns.com`）发起 DoH，策略为 `ipv4_only`。
4. 回复经反向 NAT 还原为原 DNS 服务器地址，应用看到的仍是 resolver 中那个服务器的回答。`output` 链在拒绝不经 TUN 的 53 端口流量之前，先单独放行本功能识别的 DNS 回复（经 `lo`、源为 `127.0.0.1:40`、在 zone `20262` 中、带本功能标记、应答方向），兼容客户端源端口为 53 的情况。
5. 仍进入 TUN 的端口 53 查询（例如转发流量）由 TUN 入站继续接管；`172.30.255.2` 只作为 TUN 内地址和旧版残留的识别标记。

专用核心 UID 不参与应用 DNS 改写，也没有任意公网直连权限。IPv6 DNS 不接管、直接拒绝，IPv6 路由保持不可达，`xq-tun` 上的 IPv6 关闭。核心未运行或入口没有监听时，应用 DNS 立即失败：内核替缺少的监听发出的 RST 和 ICMP 端口不可达没有 socket 属主，不被第一条丢弃，TCP 和 UDP 查询都马上被拒绝，不会等到超时，也不会回落到 WSL 原 DNS。只存在于 Windows hosts 文件或内网 DNS 的名称在 ON 时不能解析；发往 systemd-resolved stub `127.0.0.53` 的查询同样被接管（见“已知限制”）。

### 特权入口 127.0.0.1:40

2026-11-14、2026-11-15 版本的入口 `127.0.0.1:1053` 是非特权端口：核心停止或重启的间隙，同机任何用户都能监听它，收到所有 UID 被改写的 DNS。现在的入口 40 是特权端口：

- `xq-proxy.service` 的 `AmbientCapabilities` 和 `CapabilityBoundingSet` 都含 `CAP_NET_BIND_SERVICE`，核心能绑定它，其他 UID 没有这项能力。40 是 IANA 未分配的端口，常见的 `ip_unprivileged_port_start` 调整（80、53）之下仍是特权端口，`bindresvport()` 只在 512–1023 中选取。
- `net.ipv4.ip_unprivileged_port_start` 必须大于 40（内核默认 1024），否则报 `net.ipv4.ip_unprivileged_port_start 为 <值>：普通用户可以绑定 DNS 入口 127.0.0.1:40，无法保证入口只属于代理核心；…`。从 OFF 开启（干净或带残留）时不满足就拒绝；已有 ON 标记时只由 `status` 报告，不拒绝重复 ON——拒绝只会让重新启动的核心拿不回自己的入口。
- 控制器用 `systemctl show` 读取 systemd 已加载的 `xq-proxy.service`：两个能力集合都必须含 `cap_net_bind_service`，否则任何 ON 都拒绝，提示 `请安装本版本的服务单元并执行 systemctl daemon-reload`。只换控制器、不换单元时就是这种情况。

监听归属：控制器用 `ss -H -l -n -e -t -u sport = :40`（不带 `-p`）列出端口 40 上的全部 TCP/UDP socket，按固定列读出 socket 的 UID 和 inode，再扫描 `/proc/<pid>/fd` 找出持有这些 inode 的进程；`ss` 行尾的 cgroup 路径等由进程自己决定的文本一概不读。只有 `xq-proxy.service` 的 MainPID 是唯一持有者、且 UID 等于状态文件记录的核心 UID 时，socket 才算核心的。其余都是外来的：别的地址、IPv6 双栈通配绑定，以及本机没有任何进程持有的 socket（共享网络命名空间的另一个发行版的 socket，或只在消息中传递的 socket，显示为“看不到的进程”）。有外来监听时，`status` 报 `DNS 入口端口 40 上有不属于代理核心的监听：<协议> <地址> 由 <进程>（pid <N>）以 uid <N> 监听`，ON 以 `DNS 端口 40 已被其他进程占用，拒绝启用：…` 拒绝，`attach` 拒绝附加路由。

从 1053 迁移：2026-11-14、2026-11-15 版本的状态文件不记录 `dns_port`，它们产生的映射都指向 `127.0.0.1:1053`。状态记录了本功能的 zone 和标记、却没有 `dns_port=40` 时，`status` 报 `DNS 入口已改为 127.0.0.1:40，记录中的 DNS 映射仍可能指向旧入口 127.0.0.1:1053（任何用户都能监听的端口）；请执行 xq_proxyon 迁移`。下一次 ON 先装上并记录只阻断规则（新 DNS 被拒绝，不产生映射），阶段记为 `starting`，journal 记 `DNS entry moves from 127.0.0.1:1053 to 127.0.0.1:40: block-only guard loaded, mappings to the old entry are deleted`，删除本功能的全部映射并重新列出确认，然后才装完整规则，并在新入口上重启核心。已有 ON 标记时这一步在重新装回完整规则之前，没有 ON 标记（OFF 带残留）时在只读检查通过之后。迁移期间（只阻断规则装上到核心重启完成的几秒）DNS 失败；迁移被拒或中断时停在只阻断形态，已有 ON 标记时 `status` 显示“开启尚未完成”。按 `upgrade.py` 的流程在干净的 OFF 下升级时没有映射需要迁移，第一次 ON 走干净路径，第一次存盘就记下 `dns_port=40`；2026-11-28 原机器即如此（状态文件 `dns_port` 为 40、阶段 `active`，journal 没有入口迁移的记录），迁移这条路没有在宿主上走过。

### 按 glibc 的读法判断 resolver

ON 的 resolver 预检、`status` 和默认 DNS 探测都按 glibc 2.39 读 `/etc/resolv.conf`：关键字必须在行首；一行在 NUL 处结束；字段只以空格或制表符分隔；只取前 3 个 nameserver；IPv4 地址按整个字段解析（CRLF 文件的 CR 会使它作废），IPv6 地址可带 `%scope`；`options` 中以 `rotate` 开头的选项算作 rotate。glibc 打不开该文件（不存在、是目录、无权限、链接循环等）或没有接受任何 nameserver 时，查询默认的 `127.0.0.1`，ON 同样接管它。

ON 要求 glibc 会查询的 nameserver 中至少有一个 IPv4（IPv4 映射的 IPv6 地址按 IPv4 算），否则报 `默认 resolver 缺少 IPv4 DNS（IPv6 仍按策略阻断）`；可用的 IPv4 只排在第 3 个之后时，报 `默认 resolver 缺少 IPv4 DNS：glibc 只使用前 3 个 nameserver，它们都是被阻断的 IPv6，后面的 IPv4 不会被查询`。只影响效率的情况只在 `status` 中输出 `提示：` 行，见“检查”。识别旧版 TUN resolver 仍用宽松读法：带旧版管理标记，或任一 nameserver 为 `172.30.255.2`。

### 旧版 TUN resolver 的迁移

只有迁移旧版残留时才写 resolver：若 `/etc/resolv.conf` 仍带旧版管理标记或 `nameserver 172.30.255.2`，ON 恢复一次已校验的原 resolver，OFF 也只在这种情况下恢复。首次 ON 仍会保存原 resolver 作为恢复基线，并拒绝把本功能自己的 DNS 当作原 DNS。

这份基线只用于上述迁移：

- resolver 不是旧版残留时，控制器不会改写它，基线是否可用也就不影响 ON、重复 ON、OFF 和 `boot-off`，状态检查不把失效的基线报告为异常。重复 ON 遇到失效的基线时，按“WSL 原始 `/mnt/wsl/resolv.conf`（经校验）→ 当前正在使用的 resolver”的顺序换成能核实的一份；都不可用就保持不动。
- resolver 仍是旧版残留时照旧从严：已保存的基线和 WSL 原始文件都无法核实，就报 `原 DNS 备份无效，且无法核实 WSL 原 DNS；保留保护规则，拒绝误恢复 TUN DNS`，不恢复错误的 DNS，防直连规则保留；ON 时的状态检查会同时报告 `仍残留旧版 TUN resolver；需要迁移回原 DNS` 和 `原 DNS 恢复备份不可用`。

## 防直连规则

防直连和 DNS 接管都在 `inet xq_proxy` 一张表里，由 `guard_text()` 按状态文件中的核心 UID、Windows 网关和物理网卡生成，每次先用 `nft --check -f -` 校验，再用 `nft -f -` 整表替换（已有同名表时，文本前加 `delete table inet xq_proxy`）。下面是用 runpy 载入本目录控制器（只定义常量和函数，不执行 `main()`）、以样例状态 UID `999`、网关 `172.21.32.1`、网卡 `eth0` 生成的完整形态，即 ON 交给 `nft` 的文本；`nft list` 的显示格式与此不同，其他机器代入自己记录的 UID、网关和网卡：

```bash
python3 -I -c "import runpy; g = runpy.run_path('xq-proxyctl', run_name='xq_doc'); print(g['guard_text']({'uid': 999, 'host': '172.21.32.1', 'interface': 'eth0'}, dns_active=True), end='')"
```

```text
table inet xq_proxy {
      chain dns_zone_output {
        type filter hook output priority raw; policy accept;

        ip saddr 127.0.0.1 meta l4proto { tcp, udp } th sport 40 meta skuid != 999 counter drop
        ip saddr 127.0.0.1 meta l4proto { tcp, udp } th sport 40 ct zone set 20262
        ip saddr 127.0.0.1 icmp type destination-unreachable @th,240,16 40 ct zone set 20262
        meta skuid 999 return
        meta nfproto ipv4 meta l4proto { tcp, udp } th dport 53 ct zone set 20262
        meta skuid != 999 ip daddr 127.0.0.1 meta l4proto { tcp, udp } th dport 40 ct zone set 20262
      }
      chain core_mark {
        type filter hook output priority mangle; policy accept;
        meta skuid 999 ct direction original ct mark set ct mark | 0x4000000
      }

      chain dns_nat_output {
        type nat hook output priority -100; policy accept;
        ct direction reply return
        meta skuid 999 return
        ct zone != 20262 return
        ip daddr 127.0.0.1 meta l4proto { tcp, udp } th dport 40 ct mark set ct mark | 0x2000000 return
        meta nfproto ipv4 meta l4proto { tcp, udp } th dport 53 ct mark set ct mark | 0x2000000 dnat ip to 127.0.0.1:40
      }

      chain output {
        type filter hook output priority -10; policy drop;
        oifname "lo" ip saddr 127.0.0.1 meta l4proto { tcp, udp } th sport 40 ct zone 20262 ct mark & 0x2000000 != 0 ct direction reply counter accept
        meta l4proto { tcp, udp } th dport 53 oifname != "xq-tun" counter reject with icmpx type admin-prohibited
        oifname "lo" counter accept
        meta nfproto ipv4 oifname "xq-tun" counter accept
        meta skuid 999 ip daddr 172.21.32.1 tcp dport 4066 counter accept
        meta skuid 999 ip daddr 172.21.32.1 meta l4proto udp counter accept
        meta skuid != 999 counter reject with icmpx type admin-prohibited
        oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 tcp dport 4066 counter accept
        oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 meta l4proto udp counter accept
        oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 meta l4proto icmp ct state related counter accept
        counter reject with icmpx type admin-prohibited
      }
      chain forward {
        type filter hook forward priority -10; policy drop;
        meta nfproto ipv4 oifname "xq-tun" counter accept
        meta nfproto ipv4 iifname "xq-tun" ct state established,related counter accept
        counter reject with icmpx type admin-prohibited
      }
    }
```

只阻断形态（`dns_active=False`）用于 OFF 的关闭阶段、修复式开启和入口迁移：没有 `dns_nat_output` 链，`dns_zone_output` 最前面多两条拒绝，`core_mark`、`output`、`forward` 与完整形态相同：

```text
      chain dns_zone_output {
        type filter hook output priority raw; policy accept;

        meta skuid != 999 meta nfproto ipv4 meta l4proto { tcp, udp } th dport 53 counter reject with icmpx type admin-prohibited
        meta skuid != 999 ip daddr 127.0.0.1 meta l4proto { tcp, udp } th dport 40 counter reject with icmpx type admin-prohibited

        ip saddr 127.0.0.1 meta l4proto { tcp, udp } th sport 40 meta skuid != 999 counter drop
        ip saddr 127.0.0.1 meta l4proto { tcp, udp } th sport 40 ct zone set 20262
        ip saddr 127.0.0.1 icmp type destination-unreachable @th,240,16 40 ct zone set 20262
        meta skuid 999 return
        meta nfproto ipv4 meta l4proto { tcp, udp } th dport 53 ct zone set 20262
        meta skuid != 999 ip daddr 127.0.0.1 meta l4proto { tcp, udp } th dport 40 ct zone set 20262
      }
```

| 链 | 挂载点 | 作用 |
| --- | --- | --- |
| `dns_zone_output` | output，`raw`（早于连接跟踪） | 入口回包的身份、DNS 分类（见“DNS 接管”）；只阻断形态在最前面拒绝新的应用 DNS 和对入口的直接访问 |
| `core_mark` | output，`mangle`（连接跟踪之后） | 核心 UID 的 socket 发起的连接（`ct direction original`）在 conntrack 记录上设核心连接标记 `0x04000000`，不与 DNS 标记 `0x02000000` 重叠 |
| `dns_nat_output` | nat output，`-100`；只在完整形态 | 设 DNS 标记并 DNAT 到 `127.0.0.1:40` |
| `output` | filter output，`-10`，`policy drop` | 依次：本功能识别的 DNS 回包放行；其余不经 `xq-tun` 的 53 端口 TCP/UDP 拒绝（核心 UID 也一样）；`lo` 放行；进 `xq-tun` 的 IPv4 放行；核心 UID 到 Windows 网关 tcp/4066 和到网关的 UDP 放行；其他 UID 的 socket 一律拒绝；剩下的包（核心 UID 发往别处的包，以及没有 socket 属主的包）只放行带核心连接标记、原方向、经物理网卡发往 Windows 网关的 tcp/4066、UDP 和 related ICMP；其余拒绝 |
| `forward` | filter forward，`-10`，`policy drop` | 转发的 IPv4 只能进 TUN，从 TUN 回来的只能属于已有连接 |

没有 socket 的包：内核替已关闭的 socket 发出的包（TIME_WAIT 的 ACK、孤儿 socket 最后的数据和 FIN、RST、ICMP 错误）没有 socket 属主，任何 `meta skuid` 条件（`==` 和 `!=` 都一样）对它都不成立。所以放行这类包的规则排在 `meta skuid != 999 reject` 之后（其他 UID 的 socket 在此之前已被拒绝），只认 conntrack 记录上的核心连接标记；别人发起的连接上，核心只发应答方向的包，这样的连接永远不带这个标记。DNS 分类同理：无 socket 的 53 端口包也进 zone，被改写的 TCP 查询由客户端先关闭时，它的最后一个 ACK 才能按映射还原。

这些规则的来由：2026-11-27 在原机器（2026-11-14 版本）查明，`output` 链末尾 reject 的计数（正常运行时约每分钟 12 个）不是泄漏，主要是核心主动关闭到 Karing（`172.21.32.1:4066`）的连接后，内核替 TIME_WAIT/孤儿 socket 补发的最后一个纯 ACK：它没有 socket 属主，经 `eth0` 发出，被最后一条 reject 丢弃，Karing 随之重传 FIN；主要触发者是 systemd-timesyncd 的 NTP 轮询（经 TUN 走 SOCKS5 UDP ASSOCIATE，约 10 秒后核心关闭控制连接）。少量是 `eth0`、`xq-tun` 链路本地地址的 IPv6 RS/MLD/NS；另有被改写的 TCP DNS 在客户端 TIME_WAIT 时的最后一个 ACK，它不进 DNS zone、不被还原，命中 `dport 53 oifname != "xq-tun" reject`（查询本身已得到应答）。本修订用 `core_mark` 链放行核心连接的收尾包，让无 socket 的 53 端口包也进 DNS zone，并关闭 `xq-tun` 的 IPv6；`eth0` 上的 IPv6 控制包仍由最后一条拒绝。

2026-11-28 在原机器上对本修订的计数（02:18:44 ON 之后到 02:33:42，详见部署记录）：

- 最后一条 reject 从 ON 起只计了 1 个包（见下面 `xq-tun` 一条），02:23:25–02:33:42 的 617 秒内没有增加；2026-11-14 版本约每分钟 12 个。`core_mark` 的 tcp/4066 放行规则放行了 27 个 52 字节的纯 ACK，都是核心连接上没有 socket 的收尾包，与核心经 SOCKS5 中继的 27 个 NTP 数据报数量相同（同一来源是推断）；UDP 和 related ICMP 两条没有命中，其他 UID 借不到这个标记只由网络命名空间测试证明。
- 10 次由客户端先关闭的 TCP DNS 查询全部得到应答，连接在 zone `20262` 中走到 TIME_WAIT；`dport 53 oifname != "xq-tun" reject` 一直为 0，`TcpRetransSegs` 不变、`TCPAbortOnTimeout` 为 0（2026-11-14 版本：两个这样的连接就让这条规则计 20 个；同一批 4 个发往 53 端口的 TCP 查询让 `TCPAbortOnTimeout` 加 4，每条连接一次）。核心要晚约 48 秒到 1 分钟以上才关闭被接管的连接，见“已知限制”。
- 入口回包身份规则（`dns_zone_output` 中的 `th sport 40 meta skuid != 999 counter drop`）计数为 0，同期 `output` 链放行了 138 个核心从入口发出的回包，没有误伤；它的拦截效果没有机会出现，只由网络命名空间测试证明。
- 关闭 `xq-tun` 的 IPv6 挡不住它上面的第一个 IPv6 包：核心启动、启用 TUN 时，内核随即为它生成一个 IPv6 包，`attach` 关闭 IPv6 之前它已被最后一条 reject 拒绝（没有发出，不是泄漏）。两次核心启动（02:18:43、03:20:14）之后计数相同：最后一条 reject 1 个包、48 字节；`/proc/net/dev_snmp6/xq-tun` 的 `Ip6OutRequests` 1、`Ip6OutTransmits` 0、`Ip6OutDiscards` 0、`Icmp6OutMsgs` 0。48 字节是不带链路层地址选项的路由器请求（RS）的大小，这是按计数推断，没有抓包。所以核心启动时这条 reject 约多计 1 个包（核对过的两次核心启动都是如此）。控制器 `attach_routes()` 中 “IPv6 never starts on it” 的注释和 `disable_tun_ipv6()` 文档字符串中 “no router or multicast solicitation for the guard to reject” 的说法因此都不准确，下一次修订一并更正。
- `eth0` 保留 IPv6（只有链路本地地址），它自己的 RS 和 MLD 仍会偶尔计入最后一条 reject；这次没有观察到。

规则的记录与识别：每次装入后，状态文件记下 `guard_digest`（`nft --stateless list table inet xq_proxy` 输出的 sha256）、`guard_source`（本版本按记录生成的规则文本与该摘要拼接后的 sha256）和 `dns_active`。控制器据此把内核中的规则分为五种：

| 状态 | 含义 | `status` | `attach` | ON |
| --- | --- | --- | --- | --- |
| `missing` | 没有 `inet xq_proxy` 表 | `防直连规则表缺失` | 拒绝 | 修复式开启 |
| `altered` | 与记录的摘要不符（链被清空、规则被改、同名的别的表） | `DNS 接管或防直连规则与已安装摘要不匹配` | 拒绝 | 修复式开启 |
| `blocking` | 记录的是只阻断形态：一次 ON 还没有完成 | `开启尚未完成（…）：防直连规则停在只阻断形态：…` | 拒绝 | 继续完成开启 |
| `stale` | 摘要相符，但不是本版本按记录生成的（升级后尚未重载，或旧状态文件没有 `guard_source`） | `已加载的防直连规则不是本版本控制器生成的规则（升级后尚未重新加载）；防直连仍然有效，请执行 xq_proxyon 重新加载` | 放行 | 就地重载 |
| `full` | 本版本的完整形态 | 正常 | 放行 | — |

`stale` 从不阻塞 OFF 和 `boot-off`。只是规则来源不同时，再次 ON 就地重载、不重启健康的核心；从 2026-11-14/15 版本在 ON 状态下直接替换控制器时，入口迁移和配置变化都会让核心重启，这条路不推荐，见“升级已有安装”。

## 路由

| 优先级 | 规则 | 作用 |
| --- | --- | --- |
| `18400` | `iif xq-tun lookup main` | 入接口为 `xq-tun` 的包（例如经 TUN 回来的转发流量）查主表 |
| `18401` | `uidrange <核心 UID>-<核心 UID> lookup main` | 核心经主表从物理网卡到 Karing |
| `18402` | `lookup 20260`（IPv4 和 IPv6 各一条） | 其余流量查表 `20260` |

local 表的规则排在这三条之前，loopback、本机地址和 `10.255.255.254` 仍走 local 路由。表 `20260`：

| 路由 | 存在时间 | 作用 |
| --- | --- | --- |
| `default dev xq-tun`（metric 0） | `attach` 在核心建好 TUN 后添加，TUN 消失时随之消失 | 非核心的 IPv4 进入 TUN |
| `blackhole default metric 32760` | ON 在启动核心之前加上，OFF、`boot-off` 删除 | TUN 路由不在时，没有绑定设备的非核心 IPv4 止于黑洞（`EINVAL`），不落到主表 |
| IPv6 `unreachable default metric 1024` | 同上 | IPv6 一律不可达 |

黑洞的限制：它只拦没有绑定设备的流量。绑定了设备的 socket（`SO_BINDTODEVICE`、`IP_UNICAST_IF`、`IP_PKTINFO` 指定网卡）查表失败后，内核把带出口网卡的查找当作 on-link，直接从该网卡发出；这类流量只由防直连规则的 socket 属主拒绝（`meta skuid != <核心 UID> reject`）挡住。整张 `inet xq_proxy` 表被清空时，它们可以直达 Windows 宿主等同一网段的主机（见“nftables 规则集被整体清空”）。

`attach`（`xq-proxy.service` 的 `ExecStartPost`，以 root 运行）：

- 只在记录中的完整形态规则已加载时附加路由（`full` 或 `stale`）；`missing`、`altered`、`blocking` 都拒绝。
- 最多等约 5 秒，直到 `xq-tun` 恰好只有 `172.30.255.1/30` 且已启用（UP）；第一次查到设备就写 `net.ipv6.conf.xq-tun.disable_ipv6=1`，只关这一个网卡的 IPv6。这一步排在入口和规则的检查之后；原机器核对过的两次核心启动后，最后一条 reject 都有 1 个按大小和计数推断为 `xq-tun` 路由器请求的包，可见这一步晚于核心启用 TUN（推断，没有抓包），见“防直连规则”。超时时说明缺的是哪一项。
- 碰路由之前再核对一次 ON 标记，OFF 已开始时报 `关闭操作已开始，拒绝附加路由`。
- 补齐缺少的规则和常驻路由，只在没有可用的 TUN 路由时添加它；不再清空表 `20260`。然后等待核心在 `127.0.0.1:40` 上的 TCP/UDP 监听（约 3 秒内），期间出现外来监听即拒绝。

添加规则时，保留优先级上只要不是恰好一条本功能的规则就拒绝：`策略路由优先级 <N>（-4）已有不属于本功能或被改动的规则；guard 保留，拒绝覆盖`；核心 UID 变化时只替换本功能自己的旧 `18401`。OFF 只删本功能自己的规则（按完整选择器）和表 `20260` 中本功能的路由，删完重新列出核对；别人在同一优先级或同一张表里的规则和路由保留。内核按选择器删掉第一条匹配的规则，所以排在本功能规则之前、选择器也能匹配的别人的规则存在时，不误删别人的：本功能的规则保留，OFF 报错并说明要先移走那条规则。删除失败时报 `本功能的 -4 策略路由删除失败；guard 保留：…` 或 `路由表 20260 中本功能的 -4 路由删除失败；guard 保留：…`。

内核以 `ipv6.disable=1` 启动时，OFF、`boot-off` 和 OFF 状态的检查跳过 IPv6；ON 在这种内核上仍在第一次改动前失败。物理网卡的反向路径过滤为严格模式（`all` 与该网卡取较大值为 `rp_filter=1`）时，内核会丢弃 Karing 的回包，`status` 报告这一项，控制器不写任何 `rp_filter`。

## ON 与 OFF 的顺序

ON 先判断起点。没有 ON 标记，并且没有本功能的任何残留——核心未运行、没有 `inet xq_proxy` 表、resolver 不是旧版 TUN resolver、优先级 `18400`–`18402` 上没有本功能的规则、表 `20260` 中没有本功能的路由、zone `20262` 中没有本功能的 DNS 映射——才算干净的 OFF。这与 OFF 状态下 `status` 报告残留用的是同一个判定，只是遗留的运行期标记 `/run/xq-proxy-enabled` 不妨碍走干净路径。其余情况（已是 ON，或 OFF 但有残留）都按“先保护”的顺序处理。

从干净的 OFF 开启（先证明，后改动）：

1. 只读检查依赖和 DNS 接管资源：`/usr/sbin/conntrack` 可执行；其他 nft 表没有使用 conntrack mark/zone；zone `20262` 中没有别人的连接；端口 `40` 上没有任何监听（此时没有核心，任何 socket 都算外来）。
2. 入口前提：`ip_unprivileged_port_start` 大于 40；systemd 已加载的 `xq-proxy.service` 带 `CAP_NET_BIND_SERVICE`。
3. resolver 预检：按 glibc 的读法有可接管的 IPv4 DNS，且不是旧版 TUN resolver。
4. 只读检查路由资源和账号：有物理默认网关；保留优先级和表 `20260` 上没有别人的对象；TUN 子网 `172.30.255.0/30` 未被占用；原 resolver 能安全备份；专用账号 `xq-proxy` 存在。
5. 以 `xq-proxy` 用户对 Windows 网关 `4066` 做 SOCKS5 握手。此时还没有防直连规则，这次连接只到 Windows 网关。
6. 生成核心配置，写成 `/etc/xq-proxy/` 中的临时候选文件（该目录不存在时用系统临时目录）交给 `sing-box check`，随后删除候选文件；已安装的 `sing-box.json` 此时不动。
7. 删除 zone `20262` 中本功能以前留下的连接（见“conntrack 清理与 zone 归属”）。此时没有规则往 zone 里加条目，被删的都不是映射，不影响网络。
8. 以上全部通过，才保存新的状态（第一次存盘就记下 `dns_zone`、`dns_mark` 和 `dns_port=40`，阶段 `starting`，崩溃后 OFF 也能清理）、写入 ON 标记、安装完整的防直连和 DNS 接管规则、写入运行期标记和刚通过校验的配置、加上策略规则和常驻路由（都在核心启动之前），然后 `systemctl reset-failed` 并重启 `xq-proxy.service`。核心启动后，`attach` 附加 TUN 路由，等待入口监听，记下阶段 `active` 和运行中的配置与核心二进制摘要。
9. 输出状态并探测默认 DNS；配置不完整或探测失败时返回 1，防直连规则保留。

第 1–7 步任何一步失败，网络与执行前相同：没有写入 ON 标记和 `/run` 标记，没有防直连表，状态文件、路由、核心和已安装的配置都未改动。报错以 `；未改变网络` 结尾并写明原因，不提示执行 OFF，退出码为 1。例如 Windows 网关的 4066 端口拒绝连接时（原因部分随情况而变，连接超时则是 `TimeoutError: timed out`）：

```text
xq-proxy: Karing 172.21.32.1:4066 SOCKS5 握手失败：ConnectionRefusedError: [Errno 111] Connection refused；未改变网络
```

第 7 步本身失败时同样以 `；未改变网络` 结尾，但此前可能已删掉一部分本功能留下的无害连接。握手之后 Karing 才不可用的情况不在这一保证之内：核心照常启动，由第 9 步的默认 DNS 探测报告失败，防直连规则保留。

已是 ON，或 OFF 但有残留（先保护，后检查）：

1. 已是 ON、而防直连规则缺失或与记录不符时（修复式开启），先装上并记录只阻断规则，阶段记为 `repairing`，journal 记 WARNING `guard missing while ON: block-only guard loaded before the checks`（不符时为 `guard altered …`），然后才做可能拒绝的检查。只阻断规则只需要已保存的核心 UID、Windows 网关和物理网卡。
2. 改动前检查：conntrack、其他 nft 表的 conntrack mark/zone、zone `20262` 中别人的连接、端口 `40` 上运行中核心以外的监听；已有 ON 标记时还检查已加载单元的 `CAP_NET_BIND_SERVICE`，没有 ON 标记时检查端口门槛和单元能力两项入口前提。任一不满足即拒绝。已有 ON 标记、且记录中是只阻断规则时（刚装上的，或上一次未完成的开启留下的），报错说明当前处境和两条出路，例如修复式开启时端口 40 被别的程序占用：

   ```text
   xq-proxy: 开启尚未完成（上一次 xq_proxyon 中断、失败或被拒绝）：DNS 端口 40 已被其他进程占用，拒绝启用：…。防直连规则停在只阻断形态：新 DNS 被拒绝，不是直连；其余流量只能经 TUN 走代理，否则被拒绝。处理好这一项之后请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭
   未自动回退直连。恢复原网络请执行 sudo xq-proxyctl off。
   ```

   否则这次执行不改动任何东西，原样报出原因：已有 ON 标记时附带 `未自动回退直连…` 的提示，没有 ON 标记时通常附带 `上一次关闭没有完成…` 的提示。
3. 映射仍指向旧入口 1053 时迁移（见“DNS 接管”）：已有 ON 标记时在第 4 步之前，没有 ON 标记时在第 4 步的检查通过之后。
4. 已是 ON 时重新装回已保存的完整规则和运行期标记。没有 ON 标记时检查保留优先级、表 `20260` 和 TUN 子网：上面有别人的规则或路由，以 `Reserved policy routing priority is already in use` 或 `Reserved routing table is already in use` 拒绝；只有本功能自己的规则和路由，说明上一次 OFF 没有完成，拒绝并给出出路（条数随残留而变），不改动任何东西：

   ```text
   xq-proxy: 上一次 xq_proxyoff 没有完成：本功能的策略路由（-4 3 条、-6 1 条）和路由表 20260 中的路由（-4 1 条、-6 1 条）还在；请先执行 xq_proxyoff，再执行 xq_proxyon
   上一次关闭没有完成，本功能的残留配置仍在：请执行 xq_proxyoff（sudo xq-proxyctl off）完成清理；要开启代理，请在它完成之后再执行 xq_proxyon。
   ```

5. 写入 ON 标记，按当前网关、网卡和核心 UID 安装完整规则（这些有变化时，新端点在新规则装好之后才写入状态），再以 `xq-proxy` 用户做 SOCKS5 握手。握手失败时报 `Karing <网关>:4066 SOCKS5 握手失败：…`，并提示 `未自动回退直连。恢复原网络请执行 sudo xq-proxyctl off。`；ON 标记和防直连规则保留，运行中的核心和路由不动。
6. 生成 `/etc/xq-proxy/sing-box.json` 并用 `sing-box check` 校验；resolver 仍是旧版残留时恢复一次原 resolver；补齐缺少的策略规则和常驻路由。
7. 启动核心前先 `systemctl reset-failed`，以免此前的失败触到启动次数上限。没有 ON 标记时总是启动核心；已是 ON 时只在需要时重启：核心未运行；DNS 入口迁移；上游、网卡或代理用户变化；TUN 不存在、未启用或地址不符；入口 40 的 TCP/UDP 监听不完整；运行中的核心未加载最新配置，或核心二进制已变化。否则就地附加 TUN 路由、记下阶段 `active`，保持同一核心进程（2026-11-28 原机器的重复 ON 即如此：MainPID 不变，journal 只有 `on completed`，没有 `attach completed`）。防直连规则、策略规则、路由和 resolver 的问题都在不重启核心的情况下修好：重启会断开全部经代理的连接，却修不好它们。
8. 输出状态并探测默认 DNS；配置不完整或探测失败时返回 1，防直连规则保留。

这条路径上的失败不会撤除已有的保护；需要普通网络时明确执行 OFF。ON 完成后 journal 记 `on completed: configuration and default DNS healthy; controller 13d565953691`，检查失败时为 `on completed: health check failed; direct-traffic guard retained; controller …`（WARNING）。

OFF（包括启动时的 `boot-off`）：

1. 需要清理映射时，先确认 conntrack 可用；resolver 仍是旧版残留时，还要确认原 resolver 备份或 WSL 原始 `/mnt/wsl/resolv.conf` 可验证。任一不满足即报错，不做任何改动。resolver 不是旧版残留时不会被改写，失效的旧备份不影响 OFF。
2. 把防直连规则换成只阻断形态（关闭阶段）：在连接跟踪之前拒绝新的应用 DNS，去掉 DNS NAT 链，不再产生新映射。
3. 删除 ON 标记（阶段 `disabling`），再停止核心；systemd 不会在 OFF 期间重新拉起它。
4. 用 `conntrack -D -f ipv4 --zone 20262 --mark 0x2000000/0x2000000` 删除本功能的全部 DNS 映射（无论指向 40 还是旧入口 1053），以重新列出的结果为准。已连接的 UDP socket 因此在 OFF 后改用 WSL 原 DNS，再次 ON 时重新被接管。
5. 只删除本功能自己的策略规则和表 `20260` 中的路由（含黑洞），删完重新列出核对；仅当 resolver 仍是旧版残留时恢复原 resolver。
6. 删除 `inet xq_proxy` 表。此后查询直接发往 WSL 原 DNS。
7. 删除 zone `20262` 中本功能留下的其他连接，同样以重新列出为准。
8. 删除运行期标记，阶段记为 `off`，输出状态。

任何一步失败都停在那里，第 6 步之前已装上的只阻断规则保留；排除原因后再次执行 OFF 会继续清理。OFF 的退出码就是最后 `status` 的退出码，只有一个例外：本功能的东西已清理干净、只剩 zone `20262` 中别人的连接（或 zone 无法列出）时，OFF 返回 0，并在状态末尾打印：

```text
警告：关闭已完成；上面列出的 DNS conntrack zone 问题不影响现在的网络，但下一次 xq_proxyon 会因此拒绝启用
```

journal 完成事件为 `off completed: owned DNS mappings, routes and guard removed; controller 13d565953691`；有残留时为 `off completed: residual configuration detected; controller …`，只剩 zone 问题时为 `off completed: owned DNS mappings, routes and guard removed, but the DNS conntrack zone keeps the next ON from starting; controller …`，这两种记为 WARNING。`boot-off` 的事件以 `boot-off completed:` 开头，其余相同。ON 和 OFF 的完成事件末尾的 `controller` 后面是控制器文件 sha256 的前 12 位（本修订为 `13d565953691`），用来区分新旧版本写下的记录；2026-11-14、2026-11-15 版本的事件不带这一段。2026-11-28 原机器的 journal 中，升级前旧控制器 02:18:16 的 `off completed` 不带这一段，此后本修订的 `on completed`、`off completed` 和 `boot-off completed` 都以 `controller 13d565953691` 结尾。

OFF 不再停止 `xq-proxy-boot.service`（2026-11-14、2026-11-15 版本的 OFF 会停止它）。2026-11-28 原机器上两种行为都看到了：升级前旧控制器的 OFF 在 02:18:15 停止了它；发行版重启时它由启动过程重新运行，本修订 03:20:03 的 OFF 之后它仍为 `active`。被停止的启动复位单元会在之后有人启动 `multi-user.target`（`systemctl isolate multi-user.target`、`systemctl default` 等）时被 systemd 再次启动，那时代理若已开启，它的 `boot-off` 会把代理关掉；有人重启这个单元也是一样。现在 `boot-off` 只在 systemd 仍处于启动过程（`SystemState` 为 `initializing` 或 `starting`）时复位（原机器 2026-11-28 03:18:47 发行版启动时照常复位，单元为 `active (exited)`）：

- 系统已在运行（`running`、`degraded` 等）时，journal 记 WARNING `boot-off refused: systemd SystemState is running, not starting up; nothing changed`，报 `xq-proxy-boot.service 只在系统启动过程中把代理复位为 OFF；现在 systemd 的 SystemState 是 running，不在启动过程中，没有改动任何配置。要关闭代理请执行 xq_proxyoff`，退出码 1，该单元记为失败，代理状态不变。这一分支只由离线测试覆盖，没有在宿主上运行过。
- 读不到 `SystemState`（`systemctl` 超时、缺失、失败或回答异常）时，journal 记 WARNING `boot-off: systemd SystemState cannot be read; resetting to OFF as at a start`，照常复位。`systemctl` 完全不能运行时，随后停止核心的一步仍会失败。

只删除 NAT 规则不足以清除已有映射；OFF 不清空全机 conntrack，只删除本功能在 zone `20262` 中的连接。

## conntrack 清理与 zone 归属

zone `20262` 只在状态文件记下 `dns_zone=20262` 和 `dns_mark=0x02000000` 时才算本功能的；没有这项记录而 zone 中有连接时，`status` 和 ON 报 `DNS conntrack zone 20262 已被占用`。有记录时，zone 中的一条连接属于本功能，当且仅当：

- 带 DNS 标记 `0x02000000` 或核心连接标记 `0x04000000`；或
- 任一方向的元组以 `127.0.0.1:40` 或旧入口 `127.0.0.1:1053` 为源或目的（核心的迟到回答、内核替已关闭 socket 从入口发出的包、直接发往入口的查询）；或
- 原方向元组是发往 53 端口的 TCP/UDP：`dns_zone_output` 中唯一只按目的端口放入 zone 的规则产生的连接，例如只阻断形态下，socket 已关闭、映射已被删除的 TCP 查询经 TUN 发出的最后一个 ACK（没有标记，也不涉及入口）。

其余都是别人的：

| | 本功能的连接 | 别人的连接 |
| --- | --- | --- |
| `status` | DNS 映射在 OFF 时算残留（`OFF 状态仍有 N 条本功能 DNS 映射`），其余不报 | 报 `DNS conntrack zone 20262 存在不属于本功能的连接（N 条）：xq_proxyon 会因此拒绝启用；xq_proxyoff 不会删除不属于本功能的连接，请核对它们的来源，或等它们过期`，退出码 1 |
| ON | 干净 ON 在第一次改动前删除；其他 ON 不删，也不因此拒绝 | 拒绝：`DNS conntrack zone 20262 存在不属于本功能的连接，拒绝启用` |
| OFF、`boot-off` | 删除 | 不删除，也不让 OFF 失败（退出码 0，打印警告行） |

删除时带标记的按标记删（`--mark 0x2000000/0x2000000` 或 `--mark 0x4000000/0x4000000`），没有标记的按原方向元组精确删（`-p <tcp|udp> -s <源> -d <目的> --sport <源端口> --dport <目的端口>`），都带 `-f ipv4 --zone 20262`，zone 以外的连接从不触及。成功与否只看删除后再次列出的结果，不看 conntrack 的输出文本或退出码：剩余数在减少就继续删，连续 3 次不减少或总共删 50 次仍有剩余即报错，例如 `清理本功能 DNS conntrack 失败：删除 N 次后仍有 M 条映射；guard 保留：…`。`upgrade.py` 用同一规则（`zone_kind()`）把 zone 中的连接分为本功能的映射、本功能留下的其他连接和别人的连接，`tests/test_upgrade.py` 用控制器自己的 `own_flow()` 交叉核对两边一致。

## 控制锁与命令调用

`on`、`off`、`status`、`boot-off` 一次只运行一个，共用控制锁 `/run/xq-proxyctl/lock`；`attach` 由 systemd 在 `on` 持锁等待服务就绪时调用，不取锁。

- 锁目录 `/run/xq-proxyctl` 缺失时以 0700 创建；必须是 root 所有、组和其他用户没有任何权限、不是符号链接的目录（`lstat` 核对）。锁文件以 `O_NOFOLLOW` 打开（缺失时以 0600 创建），必须是 root 专用的普通文件（`fstat` 核对）。不符合时拒绝执行，例如 `控制锁目录 /run/xq-proxyctl 不是 root 专用的目录（应为 root 所有、权限 0700，且不是符号链接）；拒绝执行。核实后删除它再重试（/run 每次启动都会重建）`。
- 另一个控制器持锁时最多等 60 秒，之后报 `另一个 xq-proxyctl 正在执行：等待 60 秒后仍未拿到控制锁 /run/xq-proxyctl/lock；请等它结束后重试`，退出码 1，不附带恢复提示：这次执行什么都没改，状态归持锁者。`xq-proxy-boot.service` 的启动超时为 90 秒。
- 2026-11-14、2026-11-15 版本用 `/run/lock/xq-proxy.lock`，并且无限等待。新旧控制器的锁路径不同，手动混用时互不排斥；`upgrade.py` 不取锁，升级期间不要开关代理。

命令调用：

- 控制器、`install.py`、`upgrade.py` 的首行都是 `#!/usr/bin/python3 -I`，手动运行后两者也用 `sudo python3 -I …`。隔离模式不把脚本目录和当前目录放进模块搜索路径，也不读 `PYTHON*` 环境变量。
- Karing 握手探针以 `runuser -u xq-proxy -- /usr/bin/python3 -I -c …` 运行。2026-11-14、2026-11-15 版本没有 `-I`：`runuser` 保留当前目录，那里的 `socket.py`（或 `PYTHONPATH` 指向的模块）会以 `xq-proxy` 身份执行，而这个 UID 可以直接到达 Karing 和 Windows 宿主。
- 每个子进程固定 `cwd=/`、`PATH=/usr/sbin:/usr/bin:/sbin:/bin`、`LANG=C.UTF-8`，不继承调用者的环境（`sudo -E`、不带 `-` 的 `su`）和文件描述符（`close_fds`）。工具一律按绝对路径调用：`/usr/sbin/ip`、`/usr/sbin/nft`、`/usr/bin/ss`、`/usr/bin/systemctl`、`/usr/sbin/runuser`、`/usr/bin/python3`、`/usr/sbin/conntrack`、`/usr/bin/sing-box`。列出规则和路由时 `ip` 带 `-N`（表按编号显示），写入时也按编号指定表，与 `rt_tables` 中的名称无关。

## 依赖

安装命令见指南第 4 节：

- Python 3（`/usr/bin/python3`）、bash、systemd（`systemctl`、`systemd-analyze`）、WSL 提供的 `wslinfo`、curl。
- iproute2：`/usr/sbin/ip`（需支持 `-N -j`），以及检查 DNS 入口 TCP/UDP 40 的 `/usr/bin/ss`。
- nftables（`/usr/sbin/nft`）：内核需支持 inet NAT、conntrack zone 和 mark。
- conntrack（`/usr/sbin/conntrack`）：ON 用它检查 zone 占用，OFF 和干净 ON 用它清理本功能的 DNS 映射和留下的连接。
- util-linux：`/usr/sbin/runuser`；`install.py`、`upgrade.py` 的路由探针和隔离测试使用的 `unshare`；`tests/netns-check.py` 使用的 `/usr/bin/setpriv`。passwd（`useradd`）。
- 官方 sing-box `1.14.4` amd64 包（含 `with_gvisor`），二进制位于 `/usr/bin/sing-box`。
- 内核参数 `net.ipv4.ip_unprivileged_port_start` 大于 40（内核默认 1024）。

首次安装器的 `--check` 会检查这些命令和前提，见“首次安装器”。

已在 Ubuntu 24.04 软件源的 conntrack `1.4.8` 上验证（原机器为 `1:1.4.8-1ubuntu1`）。删除结果以重新列出为准，不再依赖 conntrack 在没有匹配条目时的 `0 flow entries have been deleted` 提示或退出码；1.4.8 之前的版本删除时遇到中途消失的条目会提前结束，控制器按剩余数重试。换用其他版本前先运行隔离测试。

## 运行时文件与资源

| 项目 | 说明 |
| --- | --- |
| `/etc/xq-proxy/sing-box.json` | 每次 ON 按当前网关和网卡重新生成，含 `tun-in` 和 DNS 入口 `dns-in`（`127.0.0.1:40`）；不含密钥 |
| `/var/lib/xq-proxy/state.json` | 仅 root 可读（目录 0700、文件 0600）：原 resolver 基线、上游端点与核心 UID、规则摘要与来源（`guard_digest`、`guard_source`、`dns_active`）、阶段（`starting`、`repairing`、`active`、`disabling`、`off`）、运行版本摘要、DNS zone/标记归属和映射指向的入口（`dns_port`） |
| `/var/lib/xq-proxy/enabled`、`/run/xq-proxy-enabled` | ON 标记与当前启动周期标记（后者 0644，供 `proxy.bash` 读取） |
| `/run/xq-proxyctl/lock` | 控制锁，目录 0700、文件 0600，均属 root |
| 内核资源 | nft 表 `inet xq_proxy`（`dns_zone_output`、`core_mark`、`dns_nat_output`、`output`、`forward`）、策略规则 `18400`–`18402`、路由表 `20260`（TUN 默认路由、`blackhole default metric 32760`、IPv6 `unreachable default metric 1024`）、`xq-tun` `172.30.255.1/30`（IPv6 关闭）、conntrack zone `20262` / DNS 标记 `0x02000000` / 核心连接标记 `0x04000000`、`127.0.0.1:40` |
| sysctl | 只写 `net.ipv6.conf.xq-tun.disable_ipv6`；只读 `net.ipv4.ip_unprivileged_port_start` 和物理网卡的 `rp_filter` |
| journal | 控制器标签 `xq-proxyctl`，`upgrade.py` 标签 `xq-proxy-upgrade` |

不要从其他机器复制 `state.json` 或生成的配置；首次 ON 会按目标机器重新生成。

## 检查

状态检查区分配置完整性与有时间限制的系统默认 DNS 探测；resolver 是 WSL 链接或被 WSL 重建，不再单独构成异常。`status` 取控制锁，所以看不到正在执行中的 ON。

ON 时按以下顺序检查，每个问题输出一行 `检查异常：…`：

1. 开启是否完成：停在只阻断形态、修复没有完成，或阶段不是 `active`（核心没有启动完成或还没有附加路由），都以 `开启尚未完成（上一次 xq_proxyon 中断、失败或被拒绝）：` 开头。
2. DNS 入口前提：端口门槛和已加载单元的 `CAP_NET_BIND_SERVICE`。排在“核心未运行”之前，因为 `xq_proxyon` 修不好这两项。
3. 映射仍可能指向旧入口 1053（待迁移）。
4. 核心运行。
5. 防直连规则：表缺失、与记录的摘要不符、不是本版本生成（stale）。
6. 运行期标记 `/run/xq-proxy-enabled`。
7. TUN 接口存在且启用，它的 IPv6 已关闭。
8. 四条策略规则、TUN 默认路由、IPv4 黑洞（缺失时报 `IPv4 黑洞回退路由缺失（TUN 消失后 IPv4 不再失败关闭）`）、IPv6 不可达路由。
9. 物理网卡不是严格的反向路径过滤。
10. resolver：glibc 会查询的 nameserver 中有 IPv4，且不是旧版残留。
11. DNS 入口：核心在 `127.0.0.1:40` 上完整监听 TCP 和 UDP，没有外来监听。
12. conntrack 可执行。
13. zone `20262` 中没有会让下一次 ON 拒绝的连接。
14. 核心配置与预期一致，运行中的核心已加载当前配置和二进制。
15. resolver 仍是旧版残留时的原 DNS 恢复备份。
16. Windows 网关和网卡与记录一致；不一致时报 `代理上游与当前 Windows 网关或网卡不一致`，需要再次 `xq_proxyon`。

全部通过后，再按 glibc 的顺序用 UDP 向会被查询的 IPv4 DNS 查询 `example.com` 的 A 记录，总计最多 4 秒。

OFF 时只检查本功能的残留（规则、路由和映射带计数）：`OFF 状态仍有代理核心、防火墙或 TUN DNS 残留`、运行期标记、`OFF 状态仍有 N 条 -4 策略路由残留`、`OFF 状态仍有路由表 20260 的 N 条 -4 路由残留`、`OFF 状态仍有 N 条本功能 DNS 映射`，以及无法列出这些对象的情况。有残留时显示 `OFF，但存在残留配置` 并建议 `xq_proxyoff`；没有残留、但 zone `20262` 中有别人的连接时显示 `OFF，但开启会被拒绝`；都没有时显示 `已关闭（恢复原网络）`。退出码见“使用”。

正常 ON 的关键输出如下，默认 DNS 地址取自目标机的 `/etc/resolv.conf`：

```text
代理状态：已开启（WSL 全流量）
防直连：已开启
DNS 接管：应用 IPv4 TCP/UDP 53 → 127.0.0.1:40 → 代理 DoH；WSL 继续管理 resolver
配置检查：DNS 入口、接管规则、路由和运行版本正常
默认 DNS 连通性：成功（默认 DNS 10.255.255.254，example.com A）
```

配置异常时以 `默认 DNS 连通性：未探测（先修复配置异常）` 跳过探测；配置完整但探测失败时显示 `配置完整，但默认 DNS 探测失败；请检查上游和服务日志。`。两种情况都返回 1。`DNS 接管：` 一行按内核中实际加载的规则描述，不只看记录：

| 已加载的规则 | `DNS 接管：` 之后的文字 |
| --- | --- |
| 本版本的完整形态 | `应用 IPv4 TCP/UDP 53 → 127.0.0.1:40 → 代理 DoH；WSL 继续管理 resolver` |
| 其他版本生成的规则（stale） | 同上，端口为记录中的入口（例如 `1053`） |
| 只阻断形态 | `暂停（防直连规则停在只阻断形态，新 DNS 被拒绝，不是直连）` |
| 表缺失 | `无（防直连规则表缺失，DNS 可能正在直连）` |
| 与记录不符，且没有 `dns_nat_output` 链 | `未生效（…新 DNS 不会被改写到 127.0.0.1:40）` |
| 与记录不符，有 `dns_nat_output` 链，或无法列出 | `未知（…）` |

ON 时 `status` 另输出 `提示：` 行，说明 glibc 读法的影响而不算异常：glibc 没有找到可用的 nameserver、使用默认的 `127.0.0.1`；被阻断的 IPv6 nameserver 排在 IPv4 之前，或启用了 `rotate`，解析会先在它上面失败一次；第 3 个之后的 nameserver 不会被查询。

```bash
sudo /usr/local/sbin/xq-proxyctl status; echo "exit $?"
sudo journalctl -u xq-proxy.service -u xq-proxy-boot.service -n 80 --no-pager
sudo journalctl -t xq-proxyctl -n 80 --no-pager
sudo nft list table inet xq_proxy
ip rule show; ip -6 rule show
ip route show table 20260; ip -6 route show table 20260    # ON 时
ss -H -l -n -t -u sport = :40
sudo conntrack -L -f ipv4 --zone 20262
sysctl net.ipv4.ip_unprivileged_port_start
systemctl show -p AmbientCapabilities -p CapabilityBoundingSet xq-proxy.service
```

`xq-proxyctl` 标签记录启停结果（`attach completed: TUN routes and local DNS TCP/UDP 40 ready; resolver unchanged`，以及上文的 `on completed: …`、`off completed: …`、`boot-off completed: …`）、修复式开启、入口迁移、`boot-off refused: …`、默认 DNS 探测失败、控制器异常，以及 systemd 运行 `boot-off` 时的状态输出；核心的连接日志仍在服务 journal 中。除普通用户运行外，控制器的每次失败都记一条 `controller failed: …`，内容与终端报错相同，例如 `controller failed: Karing 172.21.32.1:4066 SOCKS5 握手失败：…；未改变网络`。

## 首次安装器

`install.py` 只用于还没有安装本方案的 WSL2 NAT 发行版，完整步骤见指南第 7 节：

```bash
sudo python3 -I install.py --check    # 只读：前提、冲突和内核探测
sudo python3 -I install.py            # 同样的检查，通过后安装，保持 OFF
```

2026-11-27 起新增或改变的检查：

- 入口：`ip_unprivileged_port_start` 大于控制器的入口端口 40；TCP/UDP 端口 40 空闲；源 `xq-proxy.service` 的 `AmbientCapabilities=` 和 `CapabilityBoundingSet=` 各写一次、不取反，且都含 `CAP_NET_ADMIN`、`CAP_NET_RAW`、`CAP_NET_BIND_SERVICE`；安装并 `daemon-reload` 之后再核对 systemd 已加载的单元。
- 控制器按绝对路径调用的工具都存在且可执行（含 `/usr/sbin/conntrack`）。
- 内核探测：用控制器自己的 `guard_text()` 生成完整和只阻断两种规则（含 `core_mark` 链），改名为 `xq_install_probe_<pid>` 表交给 `nft --check`；在临时 `unshare --net` 命名空间里试加控制器的策略规则（含 uidrange）、IPv4 黑洞和 IPv6 不可达路由。命名空间随进程消失，宿主网络不变。
- resolver 按控制器的 glibc 读法检查：可用的 IPv4 只来自行首有空格的行、CRLF 文件，或只排在第 3 个之后时，现在会被拒绝；还能识别 `::ffff:` 形式的旧 TUN DNS。
- 已有部署的痕迹：除已安装的控制器、单元、`proxy.bash`、`/run/xq-proxy-enabled` 外，`/run/xq-proxyctl` 和旧锁 `/run/lock/xq-proxy.lock` 也算；有任何一项即拒绝。
- 目录规则比以前严格：通往系统文件安装位置（`/usr/local/sbin`、`/etc/systemd/system`、`/var/backups`、`/etc`、`/var/lib`）的每一级目录都不经符号链接打开，必须属 root 且组和其他用户不可写；目标账号家目录以上各级同样只允许 root 写；家目录以及已存在的 `~/.config`、`~/.config/xq` 必须属该账号，其他用户不可写（组可写只允许账号的主组）。路径中任何一级是符号链接即拒绝。例如较旧 Debian 的 `/usr/local/sbin`（2775 root:staff）、符号链接的 `~/.config` 现在都会被拒绝。

写入方式也改了：所有文件经目录描述符写入——在同一目录以 `O_EXCL|O_NOFOLLOW` 新建临时文件，经描述符 `fchown`、`fchmod`、`fsync`，改名后 `fsync` 目录，并核对目标名就是写入的那个文件；新目录也经描述符设置属主和权限。家目录中的东西从不按路径以 root 修改或读取，同账号的进程不能再用符号链接把 root 的写入引到别的文件（移植前的安装器就有这个竞态）。`.bashrc` 经同一个描述符检查和读取，替换后回读核对，并对回读的内容执行 `bash -n`。

`--check` 仍然只读，但以 root 执行控制器的模块代码（`exec`，只定义常量和函数）来取得入口端口、工具路径、规则和 resolver 读法，并运行上述只读探针（`nft --check`、临时 `unshare --net` 命名空间、`ss`、`ip`、`conntrack -L`、`systemctl show`）。

## 升级已有安装

已经安装本方案的机器（例如原机器）不要再运行 `install.py`，用 `upgrade.py` 原地替换四个受管文件：

| 文件 | 安装位置 | 权限与属主 |
| --- | --- | --- |
| `xq-proxyctl` | `/usr/local/sbin/xq-proxyctl` | 0755 root:root |
| `xq-proxy.service` | `/etc/systemd/system/xq-proxy.service` | 0644 root:root |
| `xq-proxy-boot.service` | `/etc/systemd/system/xq-proxy-boot.service` | 0644 root:root |
| `proxy.bash` | `<账号主目录>/.config/xq/proxy.bash` | 0644，归该账号 |

```bash
sudo python3 -I upgrade.py --check      # 只读：打印计划，不改动任何东西
sudo python3 -I upgrade.py --install    # 干净的 OFF 下备份、替换、验证；失败自动恢复
sudo python3 -I upgrade.py --rollback /var/backups/xq-proxy-before-upgrade-<UTC>-<8 位十六进制>
```

在安装本方案的普通账号下用 sudo 运行：`proxy.bash` 归 `SUDO_USER`，或用 `--user` 指定；`--root` 只用于离线测试。普通用户直接运行时只打印 `需要 root：…` 并返回 1。拒绝时先打印计划，再在 `不能升级（未改动任何东西）：` 之后列出原因和出路，返回 1；ON 时给出“先 OFF 再检查”的完整步骤。

`--check` 的前提，任何一项不满足都拒绝：

- 宿主：WSL2 内核、PID 1 是 systemd、与 PID 1 在同一个网络命名空间，否则报 `当前不在宿主（PID 1）的网络命名空间中：这里看到的开关、规则和路由不代表宿主；拒绝`。
- 源文件：四个受管文件和 `install.py` 都与 `WSL_TUN/SHA256SUMS` 一致（先在 `WSL_TUN` 执行 `sha256sum -c SHA256SUMS`）；源 `xq-proxy-boot.service` 是每次启动无条件恢复 OFF 的版本。
- 已安装文件：每个都必须是已登记的发布版（`upgrade.py` 的 `RELEASES`，包括 2026-11-14、2026-11-15 和 2026-11-27 的值，每次发布新修订时补登记），或已与源相同；其他内容视为本地修改，拒绝覆盖并给出 `diff -u` 命令。root 的文件必须属 root、只有 root 可写，`proxy.bash` 必须属该账号、组可写只允许其主组，都不能有 setuid、setgid、sticky 位，所在目录不经符号链接到达。缺少已安装文件同样拒绝（首次安装请用 `install.py`）。
- 核心与账号：`/usr/bin/sing-box` 属 root，是官方 1.14.4（含 `with_gvisor`）；`xq-proxy` 账号存在且 UID 不是 0。
- systemd：两个单元都已加载、来自 `/etc/systemd/system`、没有 drop-in；`xq-proxy-boot.service` 已启用，`xq-proxy.service` 没有设为自动启动。
- `/var/backups` 可用来存放备份。
- 干净的 OFF，独立于新旧控制器读取：没有 `/var/lib/xq-proxy/enabled` 和 `/run/xq-proxy-enabled`；核心单元为 `inactive` 或 `failed`，启动复位单元不在执行中；没有 `inet xq_proxy` 表；优先级 `18400`–`18402` 上没有任何规则；表 `20260` 为空；没有 `xq-tun`；zone `20262` 中没有任何连接（分为本功能的映射、本功能留下的其他连接和别人的连接，分别说明怎么处理）；resolver 不是旧版 TUN resolver；`state.json` 没有记录未完成的阶段（阶段为空或 `off`）。
- 新修订对本机的前提，用 `install.py` 的检查函数作用于新控制器：`ip_unprivileged_port_start` 大于 40；端口 40 空闲（被本功能运行中的核心占用时说明 OFF 后再检查）；新控制器按绝对路径调用的工具都在；有物理默认网关；`nft --check` 能载入新控制器的两种规则（表名改为 `xq_upgrade_probe_<pid>`）；临时 `unshare --net` 命名空间能容纳它的策略规则和常驻路由。

`--check` 只读，但会以 root 载入并执行新控制器和 `install.py` 的模块代码（`exec`；载入只定义常量和函数，不调用它们的 `main()`），取得最后一项检查，并运行只读探针：`nft --check`、临时 `unshare --net` 命名空间、`ss -H -l -n -t -u -p sport = :40`、`ip -j -4 route show table main`。这些代码只在源文件通过 `SHA256SUMS` 校验、且确有文件要替换时才执行。

`--install`（只在干净的 OFF 下）：

1. 把要替换的文件和 `state.json` 备份到新建的 `/var/backups/xq-proxy-before-upgrade-<UTC 时间>-<8 位随机十六进制>/`（目录 0700 root，副本 0600，逐个回读核对）；`manifest.json` 记录每个文件的路径、sha256、权限、属主、所属发布版和将要装上的 sha256。`state.json` 只备份，不恢复。
2. 再查一次干净的 OFF，并确认每个文件自检查以来没有变化。
3. 逐个原子替换：同一目录的临时文件写入后 `fchown`、`fchmod`、`fsync`，再 `os.replace`，并 `fsync` 目录。
4. 单元有变化时先 `systemd-analyze verify`，再 `systemctl daemon-reload`；systemd 中的单元比磁盘上的旧（`NeedDaemonReload=yes`）时也重载。
5. 验证：四个文件回读的 sha256、权限和属主；重载后单元正常、`NeedDaemonReload=no`、启动复位仍启用、核心单元不自启；新控制器的 `status` 退出 0；仍是干净的 OFF。

任何失败，以及 Ctrl-C、SIGHUP（终端关闭）和 SIGTERM，都按备份倒序放回已替换的文件（必要时再 `daemon-reload`），然后用放回的控制器检查状态；恢复开始后不再响应这些信号。输出无法显示（`| head`、终端已关闭）不影响升级和恢复，全部输出保存在备份目录的 `upgrade.log`。被杀死或断电而没有记下结果时，清单仍是 `backed-up`，下一次 `--install` 会补做验证，并给出这个备份的 `--rollback` 命令。`--install` 从不启停服务、从不执行 on/off，网络不变。

`--rollback <备份目录>`：只接受 `/var/backups` 下本工具建立的备份；校验清单格式、账号（UID、GID、主目录）、文件名与路径、副本 sha256、权限与属主（与 `--check` 同一规则）；升级之后又被改动的文件拒绝覆盖；只在干净的 OFF 下放回文件，必要时 `daemon-reload`，再用放回的控制器检查状态；`state.json` 保持现状，备份中的副本只供核对。回滚的输出写成备份目录中的 `upgrade.log`，覆盖安装时的记录，需要保留时先复制出来。

升级成功后 `upgrade.py` 打印验收步骤，须在用户自己的终端执行：

1. `xq_proxyon`：应返回 0 并显示公网出口 IP。
2. `xq_proxystatus`：应返回 0，已开启，没有“检查异常”行，默认 DNS 探测成功。
3. `systemctl show -p MainPID --value xq-proxy.service` 记下核心 PID，再执行一次 `xq_proxyon`，PID 应不变。
4. `xq_proxyoff`，然后 `xq_proxystatus`：已关闭，没有残留。
5. 在 Windows PowerShell 执行 `wsl --terminate <发行版名>` 完整重启发行版，重新进入后先不要 ON：`xq_proxystatus` 应为 OFF，`sudo journalctl -b -t xq-proxyctl --no-pager` 中应有一条 `boot-off completed: … controller 13d565953691`。WSL 虚拟机没有重启时，`-b` 也会列出旧控制器写下的 `boot-off completed`，它们不带这个后缀，不算数。

原机器的部署顺序如下（2026-11-28 已由用户在自己的终端按此执行，验收通过，见部署记录的“2026-11-28 部署与验收”）。其中 `xq_proxyoff`、`--install` 和 `xq_proxyon` 会改动宿主（网络或已安装文件），整套步骤必须由用户在自己的终端执行，不要在依赖本机网络的会话里执行；OFF 期间经代理的连接会断开：

```bash
cd <仓库>/WIKI/WSL_TUN && sha256sum -c SHA256SUMS      # 只读：源文件是已审阅的版本
xq_proxyoff                                           # 改动网络：由 2026-11-14 控制器恢复普通网络
xq_proxystatus                                        # 应为已关闭，没有“检查异常”行
sudo python3 -I scripts/xq-proxy/upgrade.py --check     # 只读
sudo python3 -I scripts/xq-proxy/upgrade.py --install   # 改动已安装文件，不改网络
xq_proxyon                                            # 改动网络：新控制器第一次 ON
```

然后从上面验收步骤的第 2 步接着做（第 1 步就是这里的 `xq_proxyon`）。2026-11-14 版本的 OFF 只删除带 DNS 标记的映射；zone `20262` 中本功能留下的其他连接会让 `--check` 拒绝，按它打印的提示处理，等这些连接过期即可（UDP 约 30 秒，TCP 最长约 5 分钟）。2026-11-27 在原机器只读运行 `upgrade.py --check`：计划替换控制器（`6bf4c30a…` → 当时的新版）和 `xq-proxy.service`（`c1d5352a…` → `bb58a34d…`），启动复位单元和 `proxy.bash` 不变，需要 `daemon-reload`；当时因代理为 ON、`SHA256SUMS` 尚未更新而拒绝，属于预期。`install.py --check` 因已有部署而拒绝，也属于预期。

第 5 步最好按指南第 9 节的顺序做：第 4 步之后先 `xq_proxyon`，再完整重启。从 OFF 重启时 `boot-off` 没有东西可复位，记下的却是同一句 `boot-off completed: …`，证明不了它能把 ON 复位。从 2026-11-14、2026-11-15 版本升级时，升级前的 OFF 由旧控制器执行，它会停止 `xq-proxy-boot.service`，第 4 步看不出新 OFF 是否还会停止它：重启之后再 ON、OFF，`systemctl is-active xq-proxy-boot.service` 仍为 `active` 才算核实。升级后到完整重启之前这个单元处于停止状态，不要手动启动它，也不要启动 `multi-user.target`（见“已知限制”最后一条）。

2026-11-28 原机器按上面的顺序执行（America/Los_Angeles 时间）：旧控制器的 OFF（02:18:16）没有在 zone `20262` 中留下连接，`--check` 直接通过，计划同样是替换控制器和 `xq-proxy.service`、另两个文件不变、需要 `daemon-reload`；02:18:37 `--install` 把被替换的控制器和 `xq-proxy.service` 备份到 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252/`，`daemon-reload` 后验证通过，输出 `升级完成：代理保持 OFF，网络和服务没有改动。`；02:18:44 第一次 ON 和随后的 `status` 正常（验收第 1–2 步）。第 3–5 步和指南第 9 节的检查在 03:17–03:23 完成，第 5 步按上一段的顺序从 ON 重启。`wsl -l -v` 中只有这一个发行版在运行，但重新进入后 `boot_id` 不变，WSL 虚拟机没有重启：按此推断，`boot-off` 清除的是 ON 留在内核中的规则和路由（停止期间无法列出），`journalctl -b` 同时列出 2026-11-27 19:58:40 旧控制器那一条（不带后缀）。新控制器在虚拟机冷启动（内核干净、ON 标记仍在）后的 `boot-off` 还没有观察过；`--rollback` 没有在宿主上执行过。第二终端检查由 Claude 在新的交互式 bash 中复现，不是用户执行的。

## 测试

以下命令在本目录运行。只有带 `sudo` 的两条以 root 运行；所有网络对象只建在新建的一次性网络命名空间中，不改动宿主网络，在宿主的网络命名空间中运行会被拒绝。

| 套件 | 命令 | 结果（2026-11-27/28，仓库最终文件） |
| --- | --- | --- |
| 控制器离线回归 | `python3 -I -B test_dns_reliability.py` | 145 项 OK |
| 升级工具离线演练 | `python3 -I -B tests/test_upgrade.py` | 65 项 OK |
| 安装器写入演练 | `python3 -I -B tests/test_install.py` | 14 项 OK |
| 包级与路由，rootless | `unshare --user --map-root-user --net python3 -I -B tests/netns-check.py` | 22 组 PASS，连跑 3 次；5 个需要多个真实 UID 的 DNS 组跳过 |
| 包级与路由，root | `sudo unshare --net python3 -I -B tests/netns-check.py` | 27 组 PASS（全部组），连跑 2 次 |
| 升级工具对真实内核，rootless | `unshare --user --map-root-user --net python3 -I -B tests/test_upgrade.py --netns` | OK，root 专有的 1 项跳过 |
| 升级工具对真实内核，root | `sudo unshare --net python3 -I -B tests/test_upgrade.py --netns` | OK |

`test_dns_reliability.py` 只用临时文件和模拟命令层：模拟内核只应答控制器应发出的绝对路径命令，不运行任何进程；socket、子进程和 syslog 都被替换，不联网、不写 journal、不碰宿主配置。例外只有三类，都不改动宿主：导入隔离的用例真的运行 `/usr/bin/python3`，普通用户运行的用例以当前账号运行控制器（停在 root 检查），安装器的路由探针在无特权的临时命名空间里真实执行。第一个参数可以给出另一份控制器的路径。它覆盖 2026-11-15 的“先证明后改动”和旧 DNS 备份用例，以及 2026-11-27 的修复式开启、规则记录与来源、`attach` 的等待、常驻黑洞、只删自有规则和路由、核心健康时不重启、特权入口与监听归属（含伪造的进程名和 cgroup 路径）、入口迁移、以重新列出为准的删除、zone 归属与清扫、OFF 中断后的 ON、`boot-off` 的 `SystemState` 判定、完成事件的控制器标识、控制锁、glibc 读法、`status` 退出码、普通用户运行，以及命令环境：这类用例真的运行 `/usr/bin/python3`，证明当前目录和 `PYTHONPATH` 中的 `socket.py` 不会被导入。以 root 运行时，需要普通账号的个别用例跳过。

`tests/netns-check.py` 拒绝在宿主网络命名空间或不是只有 `lo` 的命名空间中运行，开头打印所测控制器和自身的 sha256 以及运行模式。它把控制器的文件路径（状态、resolver、配置、运行期标记、锁目录）全部重定向到临时目录，systemctl 为替身（不启停任何单元），事件只记在内存。命名空间内用本目录控制器装真实规则和路由：控制器的 `on()` 和 `attach()` 只走到拒绝为止，不启动核心，其余直接调用控制器的函数（装规则、加删路由、清理映射等）。Karing 与局域网主机的替身各在自己的命名空间里、经 veth 相连。每组通过输出一行 `PASS:`，覆盖：没有 TUN 时规则和常驻黑洞的路由结果（绑定物理网卡时内核按 on-link 发出）；`attach` 等待真实 TUN 的地址和启用、先关 IPv6（这一组的替身核心在建好 TUN 约 0.6 秒后才启用它；原机器上核心启用 TUN 早于 `attach` 关闭 IPv6，见“防直连规则”）；TUN 消失后黑洞和规则保留；`attach` 拒绝被清空的链、被删的表和只阻断规则；严格 `rp_filter`；OFF 只删本功能的规则和路由；清空规则集或链后的修复式开启；核心连接的收尾包、迟到数据报的 ICMP 和核心只能到达 Karing；转发链；TCP DNS 由任一端先关闭都不留 reject 和 LAST_ACK；入口回包只认核心 UID、无监听时立即拒绝；入口归属；映射清理和 zone 归属；只阻断形态留下的连接；特权入口；入口迁移。root 模式另跑 5 组需要不同真实 UID 的 DNS 组（所有应用 UID 的 TCP/UDP DNS、客户端源端口 53、核心 UID 没有旁路、源端口复用不继承映射、同一 UDP socket 经 ON → 关闭阶段 → OFF → ON 的切换、本地入口或 TUN 丢失时保持防直连），并只在非 root 辅助进程绑定入口的瞬间临时降低命名空间的 `ip_unprivileged_port_start`。需要 `/usr/sbin/ip`、`/usr/sbin/nft`、`/usr/sbin/conntrack`、`/usr/bin/ss` 和 `/usr/bin/setpriv`。首次运行可能因自动加载 dummy 模块在宿主留下一个未启用、无地址的 `dummy0`（不影响流量，WSL 虚拟机重启后消失）：原机器 2026-11-27 17:40 出现过，19:58 的完整启动后消失，之后再运行测试又出现；2026-11-28 只重启了发行版、虚拟机没有重启，它仍在。原本没有时也可以删除它：`sudo ip link del dummy0` 会改动宿主的网络接口，须由用户在自己的终端执行。

`tests/test_upgrade.py` 给 `upgrade.py` 一个临时根目录（`--root`）和模拟宿主：内核对象、systemd 和控制器的 `status` 在内存中应答，其他命令使测试失败。它从 2026-11-14、2026-11-15 两种布局演练 `--check`、`--install`、`--rollback`、信号与中断、断开的管道和未完成的升级，比较前后整棵目录；本目录的 `install.py` 写进每个源目录及其 `SHA256SUMS`，`install.py` 的检查照常运行；并用控制器自己的 `own_flow()` 交叉核对 `zone_kind()`。`--netns` 只在新建的网络命名空间中运行（除 `lo` 外有任何接口即拒绝），对真实的 ip、nft、conntrack 演练残留探测和 `--install`/`--rollback`；命名空间是否会被当成宿主只能在 root 形式下核对，rootless 时该项跳过并说明原因。

`tests/test_install.py` 把 `install.py` 的根目录移到临时目录树，在每个关键时刻重放同账号进程的竞态（新文件一出现就换成符号链接、root 刚建好的 `~/.config/xq` 换成链接、检查 `.bashrc` 时把它换成链接等），证明家目录以外没有任何变化，也没有按路径执行 chmod 或 chown。

审查：四轮独立审查（生命周期、泄漏与安全、部署与升级、测试充分性）没有发现直接泄漏；23 条发现（0 条 critical/high、2 条 medium、16 条 low、5 条 nit）和复审追加的 7 条都已处理，代码缺陷有修复前会失败的测试，只缺测试的几条用变异体证明新测试有效。这些测试都不能替代宿主 ON/OFF、新会话和重启验收；本修订的宿主验收 2026-11-28 在原机器完成，范围见本文开头的“验证状态”。宿主上没有走过、只由这些测试覆盖的有：干净 OFF 下被拒绝的 ON、修复式开启、入口迁移、`boot-off` 拒绝、规则集被清空后的行为、入口回包规则真正丢包、其他 UID 借不到核心连接标记、`--rollback`，以及普通用户运行时的一行提示。

### 2026-11-15 修订的验证（历史记录）

2026-11-15 修订另在无特权的一次性网络命名空间（`unshare --user --map-root-user --net`，只映射一个 UID）中对真实内核做过一次演练，没有接触宿主网络。真实执行的是控制器的 `on`、`off`、`status`、`attach`，以及它们发出的 `ip`、`nft`、`ss`、`conntrack` 和 `sing-box check` 命令；systemd、核心进程和 Karing 用替身，专用核心 UID 用参数代替（把唯一的 UID 当作核心，或当作应用）。演练内容：干净 OFF 的 ON 在端口拒绝连接、无应答、不是 SOCKS5、核心拒绝配置、resolver 只有 IPv6 时，nft 规则集、策略路由、状态文件前后一致；通过预检的 ON 的命令顺序；重复 ON 握手失败时防直连表不变、握手成功时穿过已安装的防直连规则；带失效旧备份的 OFF、`boot-off` 和重复 ON；以及当时“nftables 规则集被整体清空”一节所述的现象。演练脚本和输出没有纳入仓库。需要多个 UID 或真实 systemd 的部分——不同用户之间的隔离、真实 unit 的启动与自动重启、宿主 ON/OFF——不在其中，仍以 `tests/netns-check.py` 和宿主验收为准。2026-11-15 已以 root 运行当时的 `tests/netns-check.py`（WSL_TUN 与 VPS_TUN 两份），5 组均为 PASS；真实 unit 与宿主 ON/OFF 当时待部署后验收；这一修订最终没有部署，已被 2026-11-27 修订取代，后者的宿主验收见本文开头的“验证状态”。2026-11-27 复核：仓库中 2026-11-15 修订的离线套件 77 项全过；同一套件对原机器的部署版运行时 35 failures + 11 errors，全部落在 2026-11-15 专属用例上，与当时“这些用例对 2026-11-14 版本的控制器运行时会失败或报错”的说明一致。

## nftables 规则集被整体清空

防直连和 DNS 接管都在 `inet xq_proxy` 一张表里。控制器只增删这张表，但管不了别人清空整个规则集：

- `nft flush ruleset` 删除所有表，包括本表。
- `nftables.service` 的 `ExecStop` 是 `nft flush ruleset`：单元已启动时，停止它（包括 `restart` 的停止阶段）就会清空，与配置文件内容无关。
- `nftables.service` 的 `ExecStart` 和 `ExecReload` 是 `nft -f /etc/nftables.conf`：`start`、`reload`、`restart` 是否清空，取决于该文件是否含 `flush ruleset`。Ubuntu 默认文件含这一行，原机器即如此（2026-11-15 核对时该单元在原机器上未启用、未启动，2026-11-27 核对时仍未启用）；自己维护、不含 `flush ruleset` 的配置文件被加载时不会删除本表。

ON 期间本表被清空后的结果（2026-11-27 修订）：

- DNS 接管立即消失。原机器的 resolver 是 WSL 的本地地址 `10.255.255.254`（位于 `lo`），发往它的查询命中 local 路由表，不经过表 `20260` 和 TUN，于是直接回到 WSL/Windows 的 DNS 路径；已连接的 UDP socket 的下一次查询也是如此。resolver 若是非本地地址，按策略路由仍会进入 TUN，这种情形没有单独测试。
- 其余未绑定设备的 IPv4 在核心存活期间仍按策略路由进入 TUN。显式绑定物理网卡的程序不再被拦截：查表 `20260` 失败后内核按 on-link 直接从物理网卡发出（不经网关），可以直达 Windows 宿主等同一网段的主机。
- 核心随后停止时，TUN 设备和表 `20260` 中的 TUN 默认路由一起消失，未绑定设备的 IPv4 止于常驻黑洞，不经主路由表直连；IPv6 仍被不可达路由阻断。核心若异常退出后由 systemd 重启，`attach` 因找不到本表而拒绝附加路由，黑洞继续生效。

2026-11-15 及更早的版本没有常驻黑洞：同样情况下核心停止后 IPv4 经主路由表直连出站，绑定物理网卡的程序在核心存活期间就可以直连（2026-11-15 在无特权网络命名空间演练中用真实内核确认）。

检测：`xq_proxystatus` 返回 1，显示 `防直连：缺失`、`DNS 接管：无（防直连规则表缺失，DNS 可能正在直连）` 和 `检查异常：防直连规则表缺失`。此时控制器命令失败时附带的提示是 `防直连规则表缺失：DNS 和绑定物理网卡的程序可能正在直连。请执行 sudo xq-proxyctl on 重建，或执行 sudo xq-proxyctl off 恢复原网络。`。没有定时检查，从清空到下一次执行状态命令之间没有任何提示。只清空其中一条链时规则仍失败关闭，`status` 报 `DNS 接管或防直连规则与已安装摘要不匹配`。

恢复：执行 `xq_proxyon`。它按修复式开启处理：第一处改动就是装回并记录只阻断规则（新 DNS 被拒绝，不是直连），然后才做 conntrack、zone、入口端口和单元能力的检查；通过后装回完整规则，就地补回路由，核心健康时保持同一进程。检查被拒时停在只阻断形态，`status` 显示“开启尚未完成”。也可以执行 `xq_proxyoff` 回到普通网络。

在真实内核中由 `tests/netns-check.py` 的生命周期各组验证的是：清空规则集或链后，修复式开启先装只阻断规则，检查被拒后新 DNS 被拒绝、物理网卡出口被拒、IPv4 仍进入 TUN；`attach` 拒绝附加路由；TUN 消失后黑洞和规则保留；绑定物理网卡时的 on-link 结果。检查通过之后的完整修复（装回完整规则、就地补回路由、保持同一核心进程）只由离线测试的模拟内核覆盖。没有在宿主上清空过规则集。这一节只说明保证到哪里为止，不代表清空规则集是安全操作：ON 期间不要执行 `nft flush ruleset`，也不要启动、重载、重启或停止会清空规则集的 `nftables.service`。

## 已知限制

- 干净 OFF 的预检和核心启动之间仍有间隔：握手通过之后 Karing 才不可用时，ON 照常完成，状态报告默认 DNS 探测失败，防直连规则保留；需要普通网络时执行 OFF。
- 整张 `inet xq_proxy` 表被清空（如 `nft flush ruleset`）时，发往 `10.255.255.254` 的 DNS 直达 WSL DNS，绑定物理网卡的程序可直达 on-link 主机（Windows 宿主等），未绑定设备的 IPv4 被黑洞拦下；`status` 与恢复提示会如实报告，但只能在下一次执行命令时发现。见上一节。
- conntrack 是离开 ON 的必要条件：ON 期间不要卸载它；缺少时 OFF 和 `boot-off` 会在改动前拒绝执行。
- conntrack 条目被他人清空（`conntrack -F`）后，核心的连接失去标记，之后的收尾包被拒（失败关闭）；DNS 映射由之后的查询重建。
- OFF 在删除 ON 标记之后失败时，状态显示 `OFF，但存在残留配置`，报错后附带“上一次关闭没有完成…请执行 xq_proxyoff…”的提示；排除原因后再次执行 OFF 会继续清理。本功能的策略规则或路由还在时，ON 会以“上一次 xq_proxyoff 没有完成”拒绝。
- 入口端口只防普通用户：root 或带 `CAP_NET_BIND_SERVICE` 的进程仍可在核心停止的间隙监听 `127.0.0.1:40`，收到这段时间的应用 DNS 查询（它的回答会被丢弃）；之后 `status` 会报告，`attach` 拒绝附加路由，ON 拒绝。
- `ip_unprivileged_port_start` ≤ 40 的系统（例如为 rootless 容器设为 0）不能再从 OFF 开启；已 ON 时只由 `status` 报告。
- 迁移入口期间（只阻断规则装上到核心重启这几秒）DNS 会失败；迁移中断时防直连规则停在只阻断形态，DNS 在下一次 ON 或 OFF 完成之前持续失败，`status` 显示“开启尚未完成”（没有 ON 标记时显示 `OFF，但存在残留配置`）。
- 发往 systemd-resolved stub `127.0.0.53:53` 的查询同样被接管到代理 DoH，得不到 resolved 的本地合成名称（`_gateway`、主机名返回 NXDOMAIN；`resolvectl query _gateway` 仍返回 `172.21.32.1`）。glibc 用 `hosts: files dns`，主机名由 `/etc/hosts` 解析，实际影响小。
- ON 期间从 Windows 经 WSL IP 直接访问 WSL 内的服务会失败（回包按策略路由进入 TUN）；localhost 转发不受影响。这是按路由查询推断的，没有实测。
- 同一 WSL 虚拟机中的发行版共享网络命名空间。本发行版在 ON 时停止（例如 `wsl --terminate`）而虚拟机没有重启时，防直连规则、策略路由和表 `20260` 的路由留在内核中，直到本发行版下次启动时由 `boot-off` 清除（按规则推断）：2026-11-28 原机器的重启属于这种情形（`boot_id` 不变、`dummy0` 仍在，重新进入后为干净的 OFF；停止期间的内核状态没有列出；当时没有别的发行版在运行）。这期间其他发行版的网络会受这些规则影响，没有核实；原机器 `/mnt/wsl` 下只有 `resolv.conf`。
- 核心启动时，内核可能在 `attach` 关闭 `xq-tun` 的 IPv6 之前已为它生成一个 IPv6 包（按大小和计数推断是 RS，没有抓包），被 `output` 链最后一条 reject 拒绝，没有发出，不是泄漏；原机器核对过的两次核心启动都是如此，这条 reject 因此每次核心启动约多计 1 个包。`eth0` 保留 IPv6，按规则推断它自己的 RS 和 MLD 也会偶尔计入（没有观察到）。见“防直连规则”。
- 被接管的 TCP DNS 由客户端先关闭时，核心（sing-box）要过约 48 秒到 1 分钟以上才关闭自己这一侧：2026-11-28 原机器上 10 个这样的连接约 48 秒后才进入 TIME_WAIT，另一次测试的客户端在 FIN-WAIT-2 等满 60 秒也没有收到核心的 FIN。查询早已得到应答，没有重传，也没有超时中止，无害；只是测量 TCP DNS 的收尾时，查询之后至少等 2 分钟再取计数。
- Windows 网关在 ON 期间变化只在 `status` 中报告，需要再次执行 `xq_proxyon`。
- 冲突检测偏保守：其他 nft 表只要使用 conntrack mark/zone，或本功能核心以外的程序在任意地址占用 TCP/UDP 端口 `40`，ON 都会拒绝。iptables 规则不在检测范围内：包括 iptables-legacy，以及 iptables-nft 兼容层在 `nft -j` 中显示为 `xt` 的 CONNMARK、CT --zone、connmark 等；有这类规则时需自行确认它们不改动 conntrack mark/zone。若这类外来规则把别人的 DNS 流放进 zone `20262`，OFF 和干净 ON 会把这些条目当作本功能的删掉（nft 规则集中能看到的外来 zone/mark 用法仍会拒绝开启）。
- 防直连表摘要按 `nft --stateless list table inet xq_proxy` 的文本计算；nftables 升级或手动修改该表后，状态会报告摘要不匹配，执行 `xq_proxyon` 按修复式开启重新应用即可。
- 首行 `代理状态：已开启（WSL 全流量）` 在 DNS 探测之前输出；探测失败时以退出码 1 为准。
- 长时间的 ON 期间，`status` 最多等锁 60 秒；新旧控制器的锁路径不同，手动混用时互不排斥。
- 升级后到下一次完整启动之前：旧控制器的 OFF 已停止 `xq-proxy-boot.service`（原机器 2026-11-28 02:18:15 即如此，03:18:47 发行版重启时它由启动过程重新运行，离开了这个状态），若此时有人启动 `multi-user.target`（`systemctl isolate multi-user.target`、`systemctl default`），systemd 会再次启动它，新的 `boot-off` 因系统已在运行而拒绝，该单元变为 failed、系统显示 degraded，代理开关不变；但 `isolate`（`systemctl default` 也是 isolate）会同时停止不属于目标的单元，包括没有启用的 `xq-proxy.service`：代理为 ON 时核心随之停止，防直连规则和黑洞保留（失败关闭），`status` 显示 `ON，但配置异常`（含 `代理核心未运行`），需要再次 `xq_proxyon`（拒绝这一步只由离线测试覆盖，单元、核心和系统的状态按 systemd 的行为推断，宿主上没有演练）；2026-11-15 及更早的版本在这种情况下会悄悄关闭代理。

不要通过放开非 TUN DNS、全局清空 nftables 或清空全机 conntrack 来解决异常。OFF 清理范围仅为本功能拥有的资源。
