# WSL 全流量代理部署记录

初次部署日期：2026-11-13（America/Los_Angeles）。2026-11-14 20:01 已部署本地 DNS 接管修复，并完成隔离测试及宿主 DNS、HTTPS、重复开关、核心停止和 resolver 重建模拟验收，最终保持 **ON**。当时没有实际新建 WSL 会话或完整重启发行版。此后（截至 2026-11-27）有三次完整发行版启动，每次都由启动复位恢复为 OFF，随后手动 ON 正常；但指南第 9 节要求的 OFF 联网检查和第二终端检查没有记录，因此那一版没有完成重启验收，见“2026-11-27 只读核对”。2026-11-28 02:18 本机用 `upgrade.py` 换成 2026-11-27 修订并开启，03:17–03:23 做完其余验收，`upgrade.py` 列出的第 1–5 步和指南第 9 节检查都已通过（重启的是发行版，WSL 虚拟机没有重启；第二终端检查由 Claude Code 复现），见“2026-11-28 部署与验收”。下文明确区分已验证项目与这些限制。本页记录本机安装、启用和验收过的各个版本；早先的[方案页](WSL-全流量代理方案.md)只代表部署前讨论。

2026-11-15：仓库中的控制器有过一次修订（干净 OFF 的开启前预检、收窄对旧 DNS 备份的依赖），没有部署到本机，已被 2026-11-27 修订取代，见“仓库控制器 2026-11-15 修订（未部署，已被取代）”。

2026-11-27：只读核对了本机，当时已部署的 2026-11-14 文件和哈希与本页记载一致，结果见“2026-11-27 只读核对”。仓库同时完成 2026-11-27 修订（保留 2026-11-15 的两处变化，另把 DNS 入口改为特权端口 `127.0.0.1:40`、在路由表 `20260` 常驻 IPv4 黑洞路由等），当天没有部署；已经装过本方案的机器用新增的 `upgrade.py` 原地升级，不再运行首次安装器。

2026-11-28：本机按此升级，现在运行 2026-11-27 修订（`xq-proxyctl` `13d565953691…`），验收通过，经过和结果见“2026-11-28 部署与验收”。下文除注明外描述的都是现在运行的 2026-11-27 修订；2026-11-14 版本（本机运行到 2026-11-28 02:18，文件备份在 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252`）的内容都标明版本，作为升级前的记录。两版差异、部署步骤和回滚见“2026-11-27 修订（2026-11-28 部署到本机）”。

另一台全新 WSL 请执行 [从零复现指南](../WSL_TUN/WSL-从零复现指南.md)，安装文件见 [WSL_TUN/scripts/xq-proxy](../WSL_TUN/scripts/xq-proxy/README.md)。本页的 IP、UID、PID、备份名和 ON/OFF 是原机器在不同测试时点的记录，不是新机器的固定配置或实时状态。

## 当前效果

公网连接路径为：WSL 程序 → `xq-tun` → Windows Karing 全代理端口 `4066` → Karing 所选节点。

- `xq_proxyon` 接管当前 WSL 网络命名空间中的普通程序、其他终端和后台程序的公网连接，不再仅设置当前 shell 的代理变量。
- IPv4 TCP/UDP 经 TUN 转发；应用的 IPv4 TCP/UDP DNS 查询由本地 sing-box DNS 入口接收，再通过 Karing 上游进行 DoH 查询。
- 本次实现明确阻断不支持的 IPv6，不回落到物理接口直连。
- 独立 nftables 规则（以及表 `20260` 常驻的 IPv4 黑洞路由）在代理核心停止后仍阻止公网直连；代理恢复后重新附加路由，DNS 入口随核心恢复。
- `xq_proxyoff` 先拒绝新的 DNS 查询并停止新建 DNS 改写，再停止隧道、清理本功能的 DNS 连接映射并恢复路由，最后移除本功能的防直连规则，恢复原 WSL DNS 路径。
- **每次 Ubuntu/WSL 完整启动默认 OFF**（2026-11-14 版本部署后三次完整启动的日志都是如此，见“2026-11-27 只读核对”；2026-11-27 修订在 2026-11-28 03:18 从 ON 状态重启发行版，03:18:47 的 `boot-off` 同样复位为 OFF，见“2026-11-28 部署与验收”），同一个运行环境中新开终端不会改变开关；需要代理时执行 `xq_proxyon`。之后只通过用户手动执行 `xq_proxyon/off` 切换，没有定时检查或自动重试机制。OFF 恢复普通网络，不经过 TUN。初次部署时的开机恢复 ON 设计已经停用。
- 2026-11-28 验收结束时保持 **ON**（03:20:15 开启，03:23 `status` 退出 0）；2026-11-14 修复验收结束时同样保持 ON，普通 `chris` 用户访问 GitHub、Google 均返回 HTTP 200。当前实时状态请运行 `xq_proxystatus`。

这套控制不改变 Windows 的代理开关，不从 WSL 执行 Windows 程序，也不覆盖管理员主动修改网络规则的行为。其他独立网络命名空间或独立 WSL 发行版不能仅凭本页假定已被接管。

## 使用方法

在已有终端先加载更新后的函数：

```bash
source ~/.bashrc
```

日常命令：

```bash
xq_proxyon
xq_proxystatus
```

明确需要恢复原网络时：

```bash
xq_proxyoff
```

开关需要 Linux `sudo` 权限；没有把密码写入配置或脚本。开关现在固定使用 Karing 全代理端口 `4066`，不再接受旧版 `xq_proxyon 端口` 参数。不要以普通用户直接运行 `/usr/local/sbin/xq-proxyctl`：现在的控制器只打印一行 `xq-proxy: 需要 root 权限：…` 并返回 1，不读状态目录、不写 journal（依据代码和离线测试，本机没有以普通用户运行过新控制器）；2026-11-14 版本会打印 `PermissionError` 回溯，并在 journal 留下 `controller failed`。两者都不影响网络。

`.bashrc` 现在加载 `~/.config/xq/proxy.bash`。新函数会清理旧的大小写 HTTP/HTTPS/ALL_PROXY 和 NO_PROXY 环境变量，以免把应用层代理再套进 TUN。

已经运行的程序不会被改写环境。如果它们仍保留旧的 `16791` 代理地址，需要在清除旧变量后的终端重新启动；只修改另一个终端的变量不能更新既有程序。

## 安装内容

| 项目 | 配套内容 |
| --- | --- |
| 代理核心 | 官方 sing-box `1.14.4` |
| 防火墙与连接跟踪工具 | nftables；2026-11-14 已安装 conntrack 及其库依赖 |
| 专用账号 | 非登录用户 `xq-proxy`，本机 UID `999` |
| 控制器 | `/usr/local/sbin/xq-proxyctl`，由 root 安装管理；2026-11-28 起是 2026-11-27 修订（`13d565953691…`），已装机器用 `upgrade.py` 升级 |
| 核心配置 | `/etc/xq-proxy/sing-box.json` |
| 核心服务 | `xq-proxy.service`，不随开机启动；2026-11-27 修订给核心加了 `CAP_NET_BIND_SERVICE`，用于绑定特权端口 `40` |
| 启动复位服务 | `xq-proxy-boot.service`，已启用；每次启动执行一次 `boot-off`，恢复 OFF；只在 systemd 仍在启动时复位，系统已运行时再次启动它会被拒绝（单元失败）；OFF 不再停止它 |
| 持久状态 | `/var/lib/xq-proxy/` |
| ON 标记 | `/var/lib/xq-proxy/enabled` |
| 当前启动周期标记 | `/run/xq-proxy-enabled` |
| 用户入口 | `~/.config/xq/proxy.bash` |

官方发行资产下载后验证的 SHA256：

```text
4e9b8809aed0e3ac78ad14fa3a0af533402425d736f0cc9dc75b1c03d381b614
```

该校验值对应本次下载的发行资产，不能作为其他版本或架构文件的校验值。

本功能使用自己的 systemd 服务。**不要另外启动发行包自带的 `sing-box.service`**，以免同时运行第二套核心。

## 路由、DNS 与防直连规则

| 参数 | 本次值 |
| --- | --- |
| TUN 名称 | `xq-tun` |
| TUN 地址 | `172.30.255.1/30` |
| TUN 内地址 / 旧版 TUN DNS | `172.30.255.2`；不再写入 resolver，只作 TUN 内地址和旧版残留的识别标记 |
| 本地 DNS 入口 | `127.0.0.1:40`，TCP/UDP，仅本地监听；特权端口，只归核心（2026-11-14 版本为 `127.0.0.1:1053`） |
| DNS conntrack zone / 标记位 | `20262` / `0x02000000`；核心发起的连接另带 `0x04000000` |
| TUN MTU | `1280` |
| 路由表 | `20260`；ON 期间常驻 IPv4 `blackhole default metric 32760` |
| 策略规则优先级 | `18400`、`18401`、`18402` |
| nftables 自有表 | `inet xq_proxy` |
| SOCKS5 上游 | 启动时探测的 Windows 网关，端口 `4066` |

上表是 2026-11-28 起本机运行的 2026-11-27 修订的值，部署后的只读核对与之一致，见“2026-11-28 部署与验收”。升级前的 2026-11-14 版本 DNS 入口为 `127.0.0.1:1053`，没有常驻黑洞和核心连接标记，差异见“2026-11-27 修订（2026-11-28 部署到本机）”。

控制器手动管理策略路由，sing-box 的 `auto_route` 关闭，以便由同一个控制器完整恢复自己的规则。返回 TUN 的流量和专用代理用户使用主路由表，其他流量进入表 `20260`；IPv6 对应路由明确设为不可达。表 `20260` 的 IPv4 除经 `xq-tun` 的默认路由（metric 0）外，还常驻 `blackhole default metric 32760`：TUN 消失或核心停止后，未绑定网卡的 IPv4 停在黑洞，不会落到主路由表直连；绑定了网卡的 socket 不受黑洞约束，由防直连规则挡住。

ON 时，自有 nftables OUTPUT NAT 规则将应用的 IPv4 TCP/UDP 端口 53 查询转交本地 `127.0.0.1:40`（2026-11-14 版本为 `1053`），由 sing-box 的 DNS 入口处理；TUN 内端口 53 接管也保留，处理仍进入 TUN 的 DNS（例如转发流量）。DoH 使用 `1.1.1.1:443`、TLS 名称 `cloudflare-dns.com`，显式通过 Karing SOCKS5 出站，无需系统 DNS 做启动解析。DNS 改写仅匹配连接原方向，回复不会再次改写，并经反向 NAT 还原为原 DNS 服务器地址；专用核心 UID 不参与应用 DNS 改写。ON 时应用的 IPv4 DNS 都由这条 DoH 回答，只存在于 Windows hosts 文件或内网 DNS 的名称不能解析，旧版同样如此。

修复版保留 WSL 自动生成 DNS 和 `/etc/resolv.conf` → `/mnt/wsl/resolv.conf` 的原始链接（本机为 `nameserver 10.255.255.254`），正常 ON/OFF 都不改写该文件。只有 resolver 仍是旧版残留（带本工具管理标记或 `nameserver 172.30.255.2`）时，ON 才恢复一次已校验的原 resolver，OFF 也只在这种情况下恢复；之后不再随 ON 或核心重启写入 TUN DNS。新 WSL 会话即使重建链接，查询也会在网络层被接管；OFF 后继续使用原有 Windows DNS tunneling。首次 ON 仍保存原 resolver 作为恢复基线；ON 时默认 resolver 按 glibc 的读法（关键字在行首、只取前 3 个 nameserver）至少要有一个 IPv4 DNS，只有 IPv6 DNS 的 resolver 不受支持；文件中没有可用的 nameserver 时 glibc 查询默认的 `127.0.0.1`，同样被接管。

DNS 映射使用专用 conntrack zone 和标记，避免复用 UDP 源端口时继承其他身份或上一次 ON 的映射。OFF 精确删除本功能的 DNS 映射；仅删除 NAT 规则不足以清除已有映射。不清空全机 conntrack。因此 ON 和 OFF 都依赖 `/usr/sbin/conntrack`：缺少时 ON 在改动网络前拒绝启用，需要清理 DNS 映射的 OFF 也在改动前报错。ON 前还会拒绝这些冲突：其他 nft 表使用 conntrack mark/zone、zone `20262` 中有不属于本功能的连接、端口 `40` 上有不属于核心的监听；每次 ON 都要求 systemd 已加载的 `xq-proxy.service` 带 `CAP_NET_BIND_SERVICE`，从 OFF 开启时还要求 `net.ipv4.ip_unprivileged_port_start` 大于 40（2026-11-14 版本查的是端口 `1053`）。

独立防直连规则只放行必要路径：loopback、IPv4 TUN、专用核心用户到准确 Karing 网关的 TCP4066 和动态 SOCKS UDP 中继，以及核心连接上没有 socket 的收尾包（按核心连接标记，只限经 `eth0` 发往 Karing 主机的 tcp/4066、UDP 和相关 ICMP）。未被接管的非 TUN DNS53 仍在 loopback 放行之前被拒绝；本功能已识别的 DNS 回复单独处理，以兼容客户端源端口为 53 的情况；源端口为 40 而 socket 不属于核心的包在 raw 链被丢弃。没有对所有旧 `established` 连接无条件放行，也没有给专用代理用户任意公网直连权限。forward 链同样受限制。

`output` 链末尾 reject 的计数不等于直连尝试。2026-11-14 版本下它在正常运行时约每分钟增长 12 个，主要是核心关闭 Karing 连接后没有 socket 属主的收尾 ACK，见“2026-11-27 只读核对”；现在这些收尾包按核心连接标记放行。2026-11-28 升级后实测，ON 后约 15 分钟内末尾 reject 只计 1 个包：核心启动时内核在 `xq-tun` 的 IPv6 被关闭之前为它生成的一个 IPv6 包（按大小为路由器请求 RS），被拒绝、没有发出，03:20:14 的核心启动后同样只有这 1 个；`eth0` 自己的 IPv6 控制包仍可能偶尔计入（这次没有观察到），见“2026-11-28 部署与验收”。

## 故障与重启行为

- 核心失败时，独立 guard 和表 `20260` 的黑洞路由保留，普通程序不能自动回落到物理接口直连；被接管的 DNS 查询直接失败，不会改用 WSL 原 DNS。
- 核心重启后，`ExecStartPost`（`attach`）先确认端口 `40` 没有被核心以外的进程占用、记录的完整防直连规则仍在，再等 `xq-tun` 恰好只有 `172.30.255.1/30` 且已启用（最多约 5 秒；第一次查到设备就关闭它的 IPv6），然后附加策略路由，最后等待核心在 `127.0.0.1:40` 上的 TCP/UDP 监听就绪（约 3 秒内），不改写 resolver；任一步不满足时这次启动失败，guard 和黑洞保留。该操作没有与主控制锁形成互锁。2026-11-14 版本等待的是入口 `1053`。
- 已经是 ON 时再次执行 ON，先核对 conntrack 与 DNS 资源和核心单元的 `CAP_NET_BIND_SERVICE`，再重新装回 guard；核心健康、配置和二进制未变时保持同一核心进程，防直连规则、策略路由和黑洞的问题都就地修好，不重启核心；核心未运行、端点或代理用户变化、TUN 不符、入口监听不完整、配置或二进制变化时才重启（先 `systemctl reset-failed`）。2026-11-28 03:17:29 本机核对：重复 ON 前后 MainPID 都是 175363，`NRestarts=0`，journal 没有 `attach completed`。在 ON 状态下从旧控制器升级后的第一次 ON，会因入口从 `1053` 迁到 `40`（或没有运行版本记录）重启一次核心；本机 2026-11-28 从干净的 OFF 升级，没有走这条路径。
- OFF 先拒绝新的 DNS 查询、停止新增 DNS 映射并保留 guard，在停止核心前删除 ON 标记，再停止核心、精确清理本功能 DNS 映射、只删除本功能自己的策略规则和路由（含黑洞，删完重新列出核对）并恢复必要的旧版 resolver 残留，然后移除 guard，最后删除 DNS zone 中本功能留下的其他条目。OFF 不停止 `xq-proxy-boot.service`（2026-11-14 版本的 OFF 会停止它）。OFF 中途失败时，`xq_proxystatus` 显示 `OFF，但存在残留配置`，排除原因后再次执行 `xq_proxyoff` 会继续清理。2026-11-28 03:17:40 本机第一次运行新 OFF，之后 `xq_proxystatus` 退出 0、没有残留；03:20:03 的 OFF 之后 `xq-proxy-boot.service` 仍为 `active`。
- 只有 resolver 仍是旧版残留时，ON 和 OFF 才在改动网络前核实原 resolver 恢复基线；基线无效时只接受经过检查的 WSL 原始 `/mnt/wsl/resolv.conf`，两者都无法核实则报错并保留保护规则。resolver 不是旧版残留时，失效的旧基线不影响 ON、重复 ON、OFF 和 `boot-off`（依据代码和离线测试；本机 resolver 是 WSL 链接，不会走到这条路径）。2026-11-14 版本对每一次需要清理的 OFF 和每一次重复 ON 都这样核实，2026-11-15 复核确认这会让失效的旧基线阻塞 OFF 和重复 ON。
- 从干净的 OFF 执行 ON 时先预检、后改动：只读检查、resolver 预检、Karing 握手和 `sing-box check` 全部通过才写 ON 标记、装防直连规则；任一项失败时报错以 `；未改变网络` 结尾，网络不变。2026-11-28 本机从干净的 OFF 开启了 4 次，预检都通过；失败路径只由离线和隔离测试覆盖。2026-11-14 版本先写 ON 标记并装防直连规则，再做 Karing 握手，握手失败会留下防直连规则而核心没有启动，整个发行版断网，直到执行 `xq_proxyoff`（2026-11-15 复核确认；这是把 ON 请求立即当作防直连意图的结果，不是漏保护）。
- ON 标记写在磁盘上，用于保存当前状态和恢复信息，不表示下次开机自动 ON。启动复位服务在相关用户会话之前执行一次 `boot-off`：只在 systemd 仍在启动（`SystemState` 为 `initializing` 或 `starting`）时复位，清除旧 ON 标记，清理可能残留的本功能 DNS 映射、路由（含黑洞）和 guard，恢复普通网络；读不到 `SystemState` 时照常复位；系统已运行时再次启动这个单元会被拒绝（WARNING `boot-off refused: …`，单元失败，提示用 `xq_proxyoff`），所以不能用重启它代替 OFF。此动作不会等待 Karing 上游可用。若上次在 ON 状态下终止发行版，`boot-off` 同样需要 conntrack。2026-11-28 本机从 ON 状态重启发行版（WSL 虚拟机没有重启；按 `boot_id` 不变、`dummy0` 仍在推断，内核里仍有 ON 时的规则和路由），03:18:47 的 `boot-off` 记录 `boot-off completed: owned DNS mappings, routes and guard removed; controller 13d565953691`，单元 `active (exited)`，重新进入后为干净的 OFF；系统已运行时的拒绝只由离线测试覆盖。本页归档的 unit 与现场相同（`5c71563b…`）。
- 同一个 WSL 运行环境中关闭窗口再新开终端，不一定是完整重启，因此不会自动重置已经手动开启的代理。
- `xq-proxy.service` 本身仍未单独设置开机启动；没有 health service、health timer 或 5 秒重试。
- 状态输出区分配置完整性与有时间限制的默认 DNS 探测。核心运行不等于 DNS 或上游正常；resolver 是 WSL 链接也不再单独构成异常。
- DNS 入口是特权端口 `127.0.0.1:40`：普通用户不能绑定；入口回包只认核心的 socket，源端口 40 而 socket 不属于核心的包在 raw 链丢弃；ON 和 `status` 都核对入口只由核心 MainPID 持有。root 或带 `CAP_NET_BIND_SERVICE` 的进程仍可在核心停止或重启的间隙监听，收到这段时间的查询（它的回答会被丢弃），见脚本说明的“已知限制”。2026-11-28 核对：本机 `ip_unprivileged_port_start` 为 1024，`127.0.0.1:40` 的 TCP/UDP socket 都由核心 MainPID 持有、UID 999，`1053` 无监听；那条 drop 规则计数为 0，它的拦截效果只由隔离命名空间测试证明。2026-11-14 版本的入口 `1053` 是非特权端口，占用者只在 ON 时核对，核心停止或重启的间隙同机任何程序都能监听它并收到被接管的应用 DNS。
- 2026-11-13 只通过实际启动复位单元验证了旧控制器的 `boot-off` 动作，以及新终端不改变 ON/OFF；2026-11-14 修复后也没有新建 WSL 会话或重启发行版（当天 17:46 的完整启动早于修复，运行的是旧控制器的 `boot-off`）。此后 2026-11-14 控制器经历了三次完整发行版启动（2026-11-15 06:21:27、2026-11-27 16:10:19 和 19:58:40），之前都是 ON 状态下正常关机；每次 `boot-off` 都在用户会话之前完成并恢复为 OFF，之后由用户手动 ON，结果为 `on completed: configuration and default DNS healthy`。这是运行日志证据：完整启动后复位为 OFF、随后手动 ON 正常，已观察三次。指南第 9 节要求的 OFF 时联网检查和第二终端检查没有记录，那一版**没有完成重启验收**，详见“2026-11-27 只读核对”。2026-11-27 修订于 2026-11-28 03:18 从 ON 状态重启发行版（`wsl --terminate Ubuntu`；WSL 虚拟机没有重启）：03:18:47 的 `boot-off` 复位为 OFF，重新进入后为干净的 OFF（ON 时留在内核里的规则和路由由它清除，这一点是推断，见“2026-11-28 部署与验收”）；指南第 9 节的 OFF 联网检查通过，第二终端检查由 Claude Code 在新的交互式 Bash 中复现，见“2026-11-28 部署与验收”。新控制器下的虚拟机冷启动还没有发生过。

### nftables 规则集被整体清空

防直连和 DNS 接管都在 `inet xq_proxy` 表中，2026-11-14 版本和现在运行的 2026-11-27 修订在这一点上相同；下面先写现在运行的修订的后果，2026-11-14 版本（2026-11-15 修订相同）的不同之处见本节末尾。控制器只管理这张表，下列操作会连同它一起删除：

- `nft flush ruleset`。
- `nftables.service`：`ExecStop` 是 `nft flush ruleset`，单元已启动时停止它（包括 `restart` 的停止阶段）就会清空，与配置文件内容无关；`ExecStart`、`ExecReload` 是 `nft -f /etc/nftables.conf`，是否清空取决于该文件是否含 `flush ruleset`。本机该文件是 Ubuntu 默认内容，含这一行，所以本机 `start`、`reload`、`restart` 也会清空。2026-11-15 只读核对：本机该单元为 `disabled`、`inactive`，不会在启动时自动运行；2026-11-27 复核相同。

ON 期间本表被清空后（现在运行的 2026-11-27 修订）：

- DNS 接管立即消失。本机 resolver `10.255.255.254` 是 `lo` 上的本地地址，查询命中 local 路由表、不经过表 `20260` 和 TUN，直接回到 Windows DNS 路径。
- 其余未绑定设备的 IPv4 在核心存活期间仍按策略路由进入 TUN。显式绑定物理网卡的程序不再被拦截：查表 `20260` 失败后内核按 on-link 直接从物理网卡发出（不经网关），可以直达 Windows 宿主等同一网段的主机。
- 核心随后停止时，TUN 和表 `20260` 的 TUN 默认路由一起消失，未绑定设备的 IPv4 停在常驻的黑洞路由（它不在 nft 表里，不随规则集清空），不经主路由表直连；IPv6 仍被不可达路由阻断。核心异常退出后由 systemd 重启时，`attach` 因找不到本表而拒绝附加路由，黑洞继续生效。

`xq_proxystatus` 此时返回 1，报告 `防直连：缺失`、`DNS 接管：无（防直连规则表缺失，DNS 可能正在直连）` 和 `检查异常：防直连规则表缺失`；没有定时检查，清空后到下一次执行状态命令之间没有提示。执行 `xq_proxyon` 时按修复式开启处理：第一处改动就是装回并记录只阻断形态的规则（新 DNS 被拒绝，不是直连），再做可能拒绝的检查，通过后装回完整规则；也可以执行 `xq_proxyoff` 回到普通网络。以上依据隔离命名空间中的真实内核测试和离线测试（检查通过之后的完整修复只由离线测试覆盖），没有在本机宿主上清空过规则集。

2026-11-14 版本（2026-11-15 修订相同）没有常驻黑洞：同样情况下，绑定物理网卡的程序在核心存活期间就可以直连，核心停止后 TUN 和表 `20260` 的 IPv4 默认路由一起消失，IPv4 流量直连出站；`attach` 同样因找不到本表而报错；`xq_proxyon` 通过只读检查后才装回防直连规则，再做握手等步骤。这些现象于 2026-11-15 在无特权的一次性网络命名空间中用真实内核确认（用的是 2026-11-15 修订的控制器；systemd、核心和 Karing 为替身，自动重启一项只确认了 `attach` 拒绝附加路由），没有在本机宿主上清空过规则集。

记录这些是为了说明保证到哪里为止，不代表清空规则集是安全操作：ON 期间不要执行这些操作。

## 2026-11-27 修订（2026-11-28 部署到本机）

仓库 `WSL_TUN/scripts/xq-proxy/` 现在是 2026-11-27 修订。它保留 2026-11-15 修订（从未部署）的两处变化，移植了 VPS 用户级方案 `xq-user-tun` 的几项防护，并修复了“2026-11-27 只读核对”和四轮独立审查发现的问题。2026-11-28 02:18:37 用 `upgrade.py --install` 部署到本机，02:18:44 第一次 ON，03:17–03:23 完成验收；在此之前没有在任何宿主上执行过 ON/OFF。经过和结果见“2026-11-28 部署与验收”。

| 受管文件 | 2026-11-14 版本（本机运行到 2026-11-28 02:18；2026-11-15、2026-11-27 只读核对未变） | 2026-11-27 修订（2026-11-28 02:18:37 起本机运行，部署后核对一致） |
| --- | --- | --- |
| `xq-proxyctl` → `/usr/local/sbin/xq-proxyctl` | `6bf4c30a0fd4e5bb42d519aa7ddf586a09ebd1fe2ed65eec55d8b6a136880708` | `13d565953691edf55f28845e2d86b415f7b9db5cfc37bc9631aa9bfadeb6be5e` |
| `xq-proxy.service` | `c1d5352ada541ee0eccfbe8381181e83c451b5f3cf44c3788ceb0573ce412a37` | `bb58a34dfd8f4df94b5624baf4b4ef5ace20f92ff71964f5de992a404a3b97e0`（新增 `CAP_NET_BIND_SERVICE`） |
| `xq-proxy-boot.service` | `5c71563b0b722546bc3995f06f345c02d6d311565233ed39368d97e1be3560e4` | 不变 |
| `proxy.bash` → `~/.config/xq/proxy.bash` | `7497fe2cdac850694e68e4b23867b87223638bf9c46433db33c58f6ba5928799` | 不变 |

新增的升级工具 [upgrade.py](../WSL_TUN/scripts/xq-proxy/upgrade.py)、修改后的 `install.py` 和各测试文件的校验值见 [SHA256SUMS](../WSL_TUN/SHA256SUMS)。机制细节和完整的已知限制见 [脚本说明](../WSL_TUN/scripts/xq-proxy/README.md)。

### 与 2026-11-14 版本的差异

| 项目 | 2026-11-14 版本（升级前） | 2026-11-27 修订（2026-11-28 起本机运行） |
| --- | --- | --- |
| 本地 DNS 入口 | `127.0.0.1:1053`，非特权端口：核心停止或重启的间隙，其他程序可以抢先监听 | `127.0.0.1:40`，特权端口：`xq-proxy.service` 给核心 `CAP_NET_BIND_SERVICE`，普通用户不能绑定（root 或带这项能力的进程仍可在核心停止的间隙监听，见脚本说明的“已知限制”）；源端口为 40 但 socket 不属于核心的回包被丢弃。要求 `net.ipv4.ip_unprivileged_port_start` 大于 40（本机为内核默认 1024），否则从 OFF 开启会被拒绝 |
| 查看入口 | `ss -H -l -n -t -u sport = :1053` | `ss -H -l -n -t -u sport = :40`；attach 日志为 `attach completed: TUN routes and local DNS TCP/UDP 40 ready; resolver unchanged` |
| `status` 的 DNS 行 | 固定说明 `DNS 接管：应用 IPv4 TCP/UDP 53 → 127.0.0.1:1053 → 代理 DoH；WSL 继续管理 resolver` | 按内核实际加载的规则描述：正常时是同一句（端口为 40）；规则表缺失时为 `DNS 接管：无（防直连规则表缺失，DNS 可能正在直连）`，停在只阻断形态时为 `DNS 接管：暂停（防直连规则停在只阻断形态，新 DNS 被拒绝，不是直连）` |
| `status` 退出码 | ON：配置异常或默认 DNS 探测失败为 1；OFF：核心、防直连表、旧版 TUN resolver 或保留优先级上的规则残留为 1 | 0 只表示 ON 且完整健康，或 OFF 且干净；故障、残留（另查表 `20260` 的路由、本功能的 DNS 映射和运行期标记）、开启尚未完成、DNS zone 中不属于本功能的条目都返回 1。新增 `开启尚未完成（上一次 xq_proxyon 中断、失败或被拒绝）：…`，残留带计数（例如 `OFF 状态仍有 3 条 -4 策略路由残留`）；ON 时还可能有不影响退出码的 `提示：…` 行（按 glibc 的读法说明 resolver） |
| 完成日志 | `on completed: …`、`off completed: …`、`boot-off completed: …` | 末尾加控制器 sha256 的前 12 位，例如 `boot-off completed: owned DNS mappings, routes and guard removed; controller 13d565953691` |
| 不加 sudo 运行控制器 | `PermissionError` 回溯，journal 留下 `controller failed` | 只打印一行 `xq-proxy: 需要 root 权限：…`，退出 1，不读状态目录，不写 journal |
| 控制锁 | `/run/lock/xq-proxy.lock`，没有等待上限 | `/run/xq-proxyctl/lock`（root 专用目录），最多等 60 秒，然后报 `另一个 xq-proxyctl 正在执行：…；请等它结束后重试`；新旧控制器的锁互不排斥 |
| OFF 中断后再 ON | 报英文 `Reserved policy routing priority is already in use` | 报 `上一次 xq_proxyoff 没有完成：本功能的…还在；请先执行 xq_proxyoff，再执行 xq_proxyon`；只有别人的对象占用保留优先级或路由表时才保留原来的拒绝 |
| 启动复位 | `boot-off` 每次运行都复位；普通 OFF 会停止 `xq-proxy-boot.service` | 只在 systemd 仍在启动（`SystemState` 为 `initializing` 或 `starting`）时复位，系统已运行时拒绝（退出 1）并提示用 `xq_proxyoff`；读不到 `SystemState` 时照常复位；OFF 不再停止该单元 |
| DNS zone `20262` 中有别人的条目 | ON 拒绝，`status` 不报告 | ON 拒绝，`status` 报告并返回 1；OFF 和 `boot-off` 仍完成（退出 0），末尾打印 `警告：关闭已完成；上面列出的 DNS conntrack zone 问题不影响现在的网络，但下一次 xq_proxyon 会因此拒绝启用` |

右列在 2026-11-28 本机部署和验收中实际见到的有：入口 `127.0.0.1:40` 和上面的 attach 日志、正常时的 DNS 行和 `status` 退出 0、ON/OFF/`boot-off` 完成日志末尾的 `controller 13d565953691`、OFF 不再停止启动复位单元，见“2026-11-28 部署与验收”。其余各行（不加 sudo 的提示、控制锁等待、OFF 中断后的提示、`boot-off` 拒绝、zone 中别人的条目、异常时的 DNS 行）只由离线和隔离测试覆盖。

网络层面的变化，目的是出问题时失败关闭，而不是直连：

- **常驻黑洞**：表 `20260` 常驻 IPv4 `blackhole default metric 32760`，ON 时在核心启动前装上，OFF 和 `boot-off` 删除；IPv6 仍是 `unreachable default metric 1024`。TUN 路由（metric 0）存在时黑洞不起作用；TUN 消失或核心停止后，未绑定设备的 IPv4 停在黑洞，不会落到主路由表直连。绑定了网卡的 socket（`SO_BINDTODEVICE` 等）不受黑洞约束，只由防直连规则的 socket 属主 reject 挡住。2026-11-28 本机 ON 时核对到这条路由；TUN 消失后的拦截效果只由隔离命名空间测试确认。
- **修复式开启**：ON 标记在而防直连规则缺失或被改动时，先装回并记录只阻断形态的规则，再做可能拒绝的检查；被拒时报告开启尚未完成、新 DNS 被拒绝而不是直连。核心健康时修复不重启核心，需要重启时先执行 `systemctl reset-failed`。
- **attach**：先核对 DNS 入口和防直连规则，再等 `xq-tun` 恰好只有 `172.30.255.1/30` 且已启用（最多约 5 秒），第一次查到设备就关闭它的 IPv6；只在记录的完整防直连规则已加载时附加路由，不再清空路由表。2026-11-28 本机核对：`xq-tun` 只有这个地址，`disable_ipv6` 为 1；但关闭得不够早：核对过的两次核心启动（02:18:43、03:20:14）后，`output` 链最后一条 reject 都只计 1 个 48 字节的包，`xq-tun` 的 `Ip6OutRequests` 为 1、`Ip6OutTransmits` 为 0；按大小和计数推断（没有抓包），这是内核在 IPv6 被关闭之前为 `xq-tun` 生成的路由器请求（RS），被拒绝、没有发出，不是泄漏；当天另外两次核心启动没有核对，预计相同。见“2026-11-28 部署与验收”。控制器 `attach_routes()` 中 “IPv6 never starts on it” 的注释和 `disable_tun_ipv6()` 文档字符串中 “no router or multicast solicitation for the guard to reject” 的说法因此都不准确，留到下一次修订改正。
- **规则来源**：状态文件记录防直连规则由哪一版控制器生成。升级后内核里仍是旧版规则时，`status` 报 `已加载的防直连规则不是本版本控制器生成的规则（升级后尚未重新加载）；防直连仍然有效，请执行 xq_proxyon 重新加载`，再次 ON 就地重载，不重启健康的核心。按下面的步骤从干净的 OFF 升级不会出现这种情况：2026-11-28 本机即如此，ON 后内核中规则的摘要等于状态文件的记录，`guard_source` 与本版本按记录生成的规则一致（状态为 `full`）。
- **收尾包**：核心发起的连接带 conntrack 标记 `0x04000000`，没有 socket 的收尾包按标记放行，只限 `eth0` → Karing 主机的 tcp/4066、UDP 和相关 ICMP；核心之外所有 IPv4 TCP/UDP 53 端口的包（包括没有 socket 的）都进 DNS zone，被改写的 TCP DNS 的收尾包能被还原。这针对“2026-11-27 只读核对”查明的几类 reject。隔离命名空间测试确认这两种收尾不再被拒；2026-11-28 部署后本机实测：10 次客户端先关闭的 TCP DNS 查询全部应答，这些连接在 zone `20262` 中走到 TIME_WAIT，`th dport 53 oifname != "xq-tun"` 那条 reject 保持 0；核心连接标记的 tcp/4066 放行规则在 ON 后约 15 分钟内放行 27 个没有 socket 的纯 ACK，末尾 reject 只计 1 个（上一条的 IPv6 包），见“2026-11-28 部署与验收”。
- **OFF 的清理**：只删本功能自己的规则和路由（含黑洞），删完重新列出核对；DNS 映射以重新列出的结果为准，按剩余数重试；DNS zone 中本功能留下的其他条目也一并删除。2026-11-28 本机第一次运行新 OFF（03:17:40）后 `status` 为干净的 OFF。
- **调用卫生**：控制器、`install.py`、`upgrade.py` 以 `#!/usr/bin/python3 -I` 运行，Karing 握手探针以 `runuser -u xq-proxy -- /usr/bin/python3 -I -c …` 运行，子进程固定工作目录 `/`、`PATH` 和语言环境，工具一律用绝对路径。修掉了“当前目录里的 `socket.py` 会以 `xq-proxy` 身份执行”。
- **resolver**：按 glibc 的读法解析 `/etc/resolv.conf`（关键字在行首、只取前 3 个 nameserver、地址精确匹配、识别 `options rotate`）；没有可用 nameserver 时按 glibc 的默认 `127.0.0.1`，ON 同样接管。

### 已知限制

完整列表见脚本说明的“已知限制”。与本机关系较大的几条：

- 整张 `inet xq_proxy` 表被清空（如 `nft flush ruleset`）时，发往 `10.255.255.254` 的 DNS 直达 WSL DNS，绑定物理网卡的程序可直达 on-link 主机（Windows 宿主等）；未绑定设备的 IPv4 被黑洞拦下；`status` 和恢复提示如实报告。
- ON 期间从 Windows 经 WSL IP 直接访问 WSL 内的服务会失败（回包按策略路由进 TUN），localhost 转发不受影响。这是按路由查询推断的，未实测；2026-11-14 版本相同。
- 发往 `127.0.0.53` 的查询也被接管，得不到 resolved 本地合成的名称，见“2026-11-27 只读核对”；2026-11-14 版本相同。
- 在 ON 状态下停止发行版而 WSL 虚拟机没有重启时，ON 的规则表、策略规则、表 `20260` 的黑洞和 unreachable 路由以及 zone 中的条目留在共享的网络命名空间里，直到下一次启动的 `boot-off` 清除（按规则推断；2026-11-28 的重启属于这种情形：`boot_id` 不变、`dummy0` 仍在，重新进入后为干净的 OFF，停止期间的内核状态没有列出；当时没有别的发行版在运行）。同一虚拟机里若有别的发行版在运行，这段时间它们的流量会受这些规则影响（按规则推断失败关闭，未核实）。
- conntrack 条目被他人清空（`conntrack -F`）后，核心已有的连接失去标记，之后的收尾包被拒（失败关闭）。
- `ip_unprivileged_port_start` ≤ 40 的系统（例如为无 root 容器设为 0）不能再从 OFF 开启。
- Windows 网关在 ON 期间变化只在 `status` 中报告，需要再次 `xq_proxyon`。

### 验证范围

2026-11-27/28，对仓库最终文件：

- 离线：`test_dns_reliability.py` 145 项、`tests/test_upgrade.py` 65 项、`tests/test_install.py` 14 项全部 OK。
- 隔离命名空间：无特权运行 `unshare --user --map-root-user --net python3 -I -B tests/netns-check.py`，22 组 PASS（连跑 3 次），需要多个真实 UID 的 5 组跳过；root 运行 `sudo unshare --net python3 -I -B tests/netns-check.py`，全部 27 组 PASS（连跑 2 次）；`tests/test_upgrade.py --netns` 无特权和 root 下都 OK（只能以 root 核对的 1 项在无特权时跳过）。netns-check 开头打印所测控制器和它自身的 sha256。
- 四轮独立审查（生命周期、泄漏与安全、部署与升级、测试充分性）没有发现直接泄漏；23 条发现（0 critical/high、2 medium、16 low、5 nit）和复审追加的 7 条都已修复。改了代码的每条都有修复前会失败的测试；只要求补测试的几条（被测代码本来就对），用变异测试确认新测试能发现对应的错误。
- 部署前本机只做过只读检查：`upgrade.py --check` 计划替换控制器（`6bf4c30a…` → 当时的新版）和 `xq-proxy.service`（`c1d5352a…` → `bb58a34d…`），启动复位单元和 `proxy.bash` 不变，需要 daemon-reload；当时因代理为 ON、`SHA256SUMS` 尚未更新而拒绝，属预期。2026-11-28 对最终文件再次只读运行：源文件与 `SHA256SUMS` 一致，都是已登记的 2026-11-27 发布版，计划相同（与下面“`--check` 在本机应列出”逐行一致），只因代理为 ON 而拒绝。`install.py --check` 因已有部署而拒绝，也属预期。2026-11-28 02:18 OFF 之后再次 `--check` 通过，随后 `--install` 和 ON，见“2026-11-28 部署与验收”。

**部署前（截至 2026-11-28 02:18）新版本没有在任何宿主上执行过 ON/OFF**，宿主上只运行过离线测试、隔离命名空间测试（可能留下 `dummy0`，见“2026-11-27 只读核对”）和上面的只读检查。离线测试的中间版本在 journal 留下过两条 `controller failed: 需要 root 权限：…`（2026-11-27 20:48:20、21:03:19，命令行是临时目录中的 `xq-proxyctl status` 副本），不是已安装的控制器写的；最终版本的普通用户用例不再写 journal。2026-11-28 部署后按下面的步骤完成了宿主验收（03:17–03:23），结果见“2026-11-28 部署与验收”。

### 部署与验收步骤（2026-11-28 已执行）

> **下面的命令会改动本机**：关闭和开启代理，替换 `/usr/local/sbin/xq-proxyctl` 和 `/etc/systemd/system/xq-proxy.service`，重载 systemd，重启发行版。必须由用户在自己的终端里执行，不要在依赖本机网络的会话里执行（例如经这台 WSL 的 TUN 联网的 Claude Code、SSH 或其他远程会话）：OFF 期间经代理的连接会断开。本节写于部署之前；2026-11-28 用户按它执行，结果记在“2026-11-28 部署与验收”。

适用于任何已装机器的同一流程见[从零复现指南](../WSL_TUN/WSL-从零复现指南.md)第 12 节；这里按原机器写出命令和预期输出。

前提：仓库是已审阅的 2026-11-27 修订，`SHA256SUMS` 已列出新文件（在 `WSL_TUN` 目录执行 `sha256sum -c SHA256SUMS`，应全部为 `OK`）。`upgrade.py` 会核对要安装的四个源文件和 `install.py` 与 `SHA256SUMS` 一致，不一致就拒绝。仓库不在 `~/vpsinit` 时按实际位置设置：

```bash
XQ_WSL_TUN="$HOME/vpsinit/WIKI/WSL_TUN"
```

可选：仍为 ON 时先运行一次只读检查。它会因为代理为 ON 而拒绝（退出 1），但会列出其余问题，提前处理可以缩短 OFF 的时间：

```bash
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --check
```

升级：

```bash
xq_proxyoff                                                          # 改动本机：恢复普通网络，断开经代理的连接
xq_proxystatus                                                       # 应返回 0：代理状态：已关闭（恢复原网络），没有“检查异常”行
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --check    # 只读：打印计划，应返回 0
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --install  # 改动本机：备份、替换、daemon-reload、验证
```

`--check` 在本机应列出（2026-11-28 的实际输出与下面逐行相同）：

```text
  替换  /usr/local/sbin/xq-proxyctl：2026-11-14 发布版 6bf4c30a0fd4… → 本目录版本 13d565953691…（0755 root:root）
  替换  /etc/systemd/system/xq-proxy.service：2026-11-14、2026-11-15 发布版 c1d5352ada54… → 本目录版本 bb58a34dfd8f…（0644 root:root）
  不变  /etc/systemd/system/xq-proxy-boot.service：已是本目录的版本（0644 root:root）
  不变  /home/chris/.config/xq/proxy.bash：已是本目录的版本（0644 chris）
systemd：xq-proxy.service 有变化，替换后核对并执行 systemctl daemon-reload
```

之后还有 `状态文件：/var/lib/xq-proxy/state.json（只备份，不改动）` 和 `开关与残留：干净的 OFF（…）`，最后是 `检查通过，未改动任何东西。` 和 `--install` 的完整命令。`--check` 还核对 sing-box 1.14.4、`xq-proxy` 账号、两个单元的加载状态（不接受 drop-in，启动复位须启用、核心单元不自启）和宿主网络命名空间；不经任何一版控制器，自己核对干净的 OFF（开关标记、核心、nft 表、优先级 `18400`–`18402` 的规则、表 `20260` 的路由、`xq-tun`、zone `20262` 的条目、旧版 resolver）；并按 `install.py` 的检查确认新版本能在本机开启：端口门槛、端口 40 空闲、控制器按绝对路径用到的工具、`nft --check` 试载新规则、在临时网络命名空间中试加策略路由和常驻路由。它不改动任何东西。

`--install` 依次：在 `/var/backups/xq-proxy-before-upgrade-<UTC 时间>-<8 位随机十六进制>`（0700）备份要替换的文件和 `state.json`，写入记录路径、sha256、权限、属主和发布版本的 `manifest.json`；逐个原子替换；单元有变化时先 `systemd-analyze verify`，再 `systemctl daemon-reload`；核对回读的哈希、权限和属主、`NeedDaemonReload=no`，以及新控制器的 `status` 退出 0 且仍是干净的 OFF。成功时打印 `升级完成：代理保持 OFF，网络和服务没有改动。`、下面的验收步骤和 `--rollback` 命令，全部输出另存为备份目录中的 `upgrade.log`，改动事件另记入 journal 的 `xq-proxy-upgrade` 标签（`sudo journalctl -t xq-proxy-upgrade --no-pager`）。`upgrade.py` 从不启停服务、从不执行 on/off，也不取控制器的锁，运行期间不要开关代理。

验收（改动本机）：

```bash
xq_proxyon                                          # 应返回 0 并显示公网出口 IP
xq_proxystatus                                      # 应返回 0：已开启，没有“检查异常”行，默认 DNS 探测成功
ss -H -l -n -t -u sport = :40                       # 应有 127.0.0.1:40 的 TCP LISTEN 和 UDP UNCONN；sport = :1053 应无输出
systemctl show -p MainPID --value xq-proxy.service  # 记下核心 PID
xq_proxyon                                          # 重复 ON 不重启健康的核心
systemctl show -p MainPID --value xq-proxy.service  # 应与上面相同
xq_proxyoff
xq_proxystatus                                      # 应返回 0：已关闭，没有残留
```

下一步按指南第 9 节的顺序做（2026-11-28 即如此）：上面的 OFF 和状态检查通过后，先 `xq_proxyon`（从干净的 OFF 开启，核心 PID 会变）并确认 `xq_proxystatus` 返回 0，再停止发行版。只从 OFF 重启时 `boot-off` 无事可复位，却记下同一句完成日志，只能证明新 `boot-off` 运行过；从 ON 重启才验证它能把 ON 复位为 OFF。

再在 **Windows PowerShell** 执行 `wsl --terminate <发行版名>`（`wsl -l -v` 列出名称，指南第 9 节的例子是 `Ubuntu`），完整重启发行版。重新进入后先不要 ON：

```bash
xq_proxystatus                                  # 应返回 0：已关闭
sudo journalctl -b -t xq-proxyctl --no-pager    # 应有 boot-off completed: … controller 13d565953691
sha256sum /usr/local/sbin/xq-proxyctl           # 应以 13d565953691 开头
getent ahostsv4 ip.sb
curl --disable -4 --connect-timeout 5 --max-time 15 https://icanhazip.com
```

`13d565953691` 是新控制器 sha256 的前 12 位。WSL 没有重启虚拟机时，`-b` 也会列出升级前旧控制器写的 `boot-off completed`，它们不带这个前缀，不算数（2026-11-28 即如此：`-b` 还列出了 2026-11-27 19:58:40 的旧记录）。最后两行是指南第 9 节的 OFF 联网检查；之后再手动 ON，新开第二个终端运行 `xq_proxystatus` 和 `getent ahostsv4 ip.sb`。这两项 2026-11-28 都已完成：OFF 联网检查由用户执行并通过；第二终端检查由 Claude Code 在新的交互式 Bash 中复现，不是用户在第二个终端里做的，见“2026-11-28 部署与验收”。记录结果时不要写入公网出口 IP。

### 回滚

回滚把 `--install` 的备份放回原位，同样只在干净的 OFF 下执行（改动本机）：

```bash
xq_proxyoff
xq_proxystatus
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --rollback /var/backups/xq-proxy-before-upgrade-<UTC 时间>-<随机>
```

备份目录以 `--install` 最后打印的命令为准（本机 2026-11-28 为 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252`），也可以用 `ls -d /var/backups/xq-proxy-before-upgrade-*` 列出。`--rollback` 校验清单和每个副本的 sha256 后放回文件，单元有变化时执行 `daemon-reload`，最后运行恢复后控制器的 `status`，正常时输出 `回滚完成：代理保持 OFF，网络和服务没有改动。`；升级之后又被改动过的文件拒绝覆盖，需要人工核对。它把自己的输出写成备份目录中的 `upgrade.log`，覆盖安装时的记录；要保留安装记录，回滚前先复制出来。`state.json` 保持现状，备份中的副本只供核对；按审查结论，旧控制器会忽略新版写入的多余字段（没有在宿主上演练过）。回滚后本机回到 2026-11-14 版本：DNS 入口回到 `1053`，OFF 又会停止 `xq-proxy-boot.service`，`boot-off` 没有 `SystemState` 门槛、完成日志不带控制器后缀，“故障与重启行为”中记录的 2026-11-14 版本的问题（干净 OFF 下握手失败会断网、失效的旧 DNS 基线会阻塞 OFF 等）也一并回来。

### 某一步失败时

| 步骤 | 处理 |
| --- | --- |
| `xq_proxyoff` | 状态显示 `OFF，但存在残留配置` 时，排除报错原因后再执行一次（见“故障与重启行为”）；回到干净的 OFF 之前不要继续 |
| `--check` 返回 1 | 没有改动任何东西。逐项处理 `不能升级（未改动任何东西）：` 下列出的原因后重跑：代理为 ON 或不是干净的 OFF → 按它给出的步骤先 OFF；`源文件与 …/SHA256SUMS 不一致` → 工作树不是已审阅的版本，用 `git status` 和 `sha256sum -c SHA256SUMS` 核对，不要为了通过检查而重算 `SHA256SUMS`；已安装文件“既不是本目录的版本，也不是已发布的版本” → 视为本地修改，先用提示中的 `diff -u` 人工核对，工具不会覆盖；zone `20262` 中有本功能留下、没有 DNS 标记的连接 → 2026-11-14、2026-11-15 版本的 OFF 删不掉（2026-11-28 本机没有遇到），等它们过期（UDP 约 30 秒，TCP 最长约 5 分钟）或按提示删除；zone 中有不属于本功能的连接 → 先查明是哪个程序在用；端口门槛、端口 40、缺少工具、新规则或路由试载失败 → 先解决（2026-11-27 只读查看时，本机端口门槛为 1024，端口 40 无人监听） |
| `--install` 失败或被中断 | 自动按备份放回已替换的文件（Ctrl-C、关闭终端、SIGTERM 同样如此），打印 `已恢复本次替换前的文件；代理保持 OFF，网络没有改动。`，备份和 `upgrade.log` 保留。恢复没有全部完成时按提示执行 `--rollback`。进程被强制结束或机器停止、没来得及记下结果时，重跑 `--install`：它会发现未完成的备份，补做验证并给出对应的 `--rollback` 命令 |
| 升级后 `xq_proxyon` 被拒绝，报错以 `；未改变网络` 结尾 | 这是从干净的 OFF 开启时的预检，网络、ON 标记和状态都没有改动，不需要 OFF；按原因处理（Karing 握手、resolver、端口 40 或端口门槛、`xq-proxy.service 的 … 没有 CAP_NET_BIND_SERVICE` 等），或回滚 |
| ON 之后 `xq_proxystatus` 返回 1 | 防直连规则保留，不会回落直连；按 `检查异常：` 逐项处理，或执行 `xq_proxyoff` 回到普通网络，再决定是否回滚 |
| `--rollback` 返回 1 | 备份清单或副本校验不过、文件在升级后又被改动、不是干净的 OFF 时拒绝，什么都没改，按列出的原因处理；显示 `文件已恢复，但恢复后的检查不正常` 时文件已放回，执行 `xq_proxystatus` 查看 |
| 重启后不是 OFF，或 journal 中没有带新前缀的 `boot-off completed` | `sudo journalctl -b -u xq-proxy-boot.service --no-pager` 查看启动复位；需要普通网络时执行 `xq_proxyoff`（函数未加载时用 `sudo /usr/local/sbin/xq-proxyctl off`） |

## 2026-11-28 部署与验收

2026-11-28（America/Los_Angeles）本机按上面的“部署与验收步骤（2026-11-28 已执行）”从 2026-11-14 控制器升级到 2026-11-27 修订，并完成 `upgrade.py` 列出的验收第 1–5 步和指南第 9 节的检查。改动本机的命令（OFF、`upgrade.py --install`、ON、`wsl --terminate`）都由用户在自己的终端执行；需要 root 的读取（`nft list`、`conntrack -L`、`/proc/<pid>/fd`、`state.json` 和计数采样）由用户授权的 sudo 只读完成，没有借此改动规则、路由、服务或已安装文件。第二终端检查不是用户做的，由 Claude Code 复现，见下面的“验收（03:17–03:23）”。公网出口 IP 不记录。

### 升级（upgrade.py）

| 时间 | 用户执行 | 结果 |
| --- | --- | --- |
| 升级前 | `cd ~/vpsinit/WIKI/WSL_TUN && sha256sum -c SHA256SUMS` | 24 项全部 `OK` |
| 02:18:15–16 | `xq_proxyoff`（2026-11-14 控制器） | journal `off completed: owned DNS mappings, routes and guard removed`（旧格式，没有 `controller` 后缀）；systemd 02:18:15 先停止 `xq-proxy-boot.service`（旧 OFF 的行为，新 OFF 不再这样），02:18:16 停止 `xq-proxy.service` |
| 随后 | `xq_proxystatus` | `代理状态：已关闭（恢复原网络）`，没有 `检查异常` 行 |
| 随后 | `sudo python3 -I scripts/xq-proxy/upgrade.py --check` | 通过，见下 |
| 02:18:37 | `sudo python3 -I scripts/xq-proxy/upgrade.py --install` | 备份、替换、`daemon-reload`、核对，见下 |
| 02:18:43–44 | `xq_proxyon`（新控制器，从干净的 OFF 开启） | journal `attach completed: TUN routes and local DNS TCP/UDP 40 ready; resolver unchanged`、`on completed: configuration and default DNS healthy; controller 13d565953691` |
| 随后 | `xq_proxystatus` | 与 ON 的状态输出相同，健康 |

`--check` 列出的源文件为 `xq-proxyctl sha256 13d565953691…（即 2026-11-27 发布版）`、`xq-proxy.service sha256 bb58a34dfd8f…（即 2026-11-27 发布版）`，启动复位单元和 `proxy.bash` 为 `（即 2026-11-14、2026-11-15、2026-11-27 发布版）`；`替换`、`不变` 四行和 `systemd：…daemon-reload` 一行与“`--check` 在本机应列出”逐行相同。残留一行为 `开关与残留：干净的 OFF（没有 ON 标记、防直连规则表、策略路由 18400-18402、路由表 20260 的路由、xq-tun 和 conntrack zone 20262 中的连接）`：旧 OFF 这次没有在 zone `20262` 留下连接，不用等待。最后一行以 `检查通过，未改动任何东西。` 开头，后接 `--install` 的完整命令。

`--install`：

- 备份到 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252`：目录 0700 root，`manifest.json`、`state.json`、`upgrade.log`、`xq-proxyctl`、`xq-proxy.service` 都是 0600 root。
- `manifest.json` 的格式为 `xq-proxy-upgrade-backup/1`，`created` 和 `installed` 都是 `2026-11-28T10:18:37Z`（UTC）；每个替换的文件记下旧 sha256 和发布版（`xq-proxyctl` `6bf4c30a…`、`2026-11-14`；`xq-proxy.service` `c1d5352a…`、`2026-11-14、2026-11-15`）以及装上的 sha256；`state.json` 一项为 `restore: false`；`units_changed: ["xq-proxy.service"]`，`result: "installed"`。
- 输出依次是 `已替换 /usr/local/sbin/xq-proxyctl`、`已替换 /etc/systemd/system/xq-proxy.service`、`已执行 systemctl daemon-reload`、`已核对：四个文件的 sha256、权限和属主与本目录版本一致`、`已核对：systemd 已加载新单元，启动复位仍启用，核心单元不自启`、新控制器 `status` 的 OFF 输出、`已核对：status 退出码 0；仍是干净的 OFF` 和 `升级完成：代理保持 OFF，网络和服务没有改动。`，然后是五步验收和 `--rollback` 命令；全部输出存为备份目录中的 `upgrade.log`。
- journal 标签 `xq-proxy-upgrade` 02:18:37：`upgrade installed: xq-proxyctl 13d565953691…, xq-proxy.service bb58a34dfd8f…; daemon-reload; backup /var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252`。

新控制器第一次 ON 的关键输出行是 `代理状态：已开启（WSL 全流量）`、`防直连：已开启`、`DNS 接管：应用 IPv4 TCP/UDP 53 → 127.0.0.1:40 → 代理 DoH；WSL 继续管理 resolver`、`配置检查：DNS 入口、接管规则、路由和运行版本正常` 和 `默认 DNS 连通性：成功（默认 DNS 10.255.255.254，example.com A）`，另有公网出口 IP（不记录）。这是从干净的 OFF 开启，预检全部通过后才改动网络。`upgrade.py` 列出的验收第 1–2 步到此完成。

### 部署后只读核对（02:21–02:55）

| 项目 | 结果 |
| --- | --- |
| 已安装文件 | `/usr/local/sbin/xq-proxyctl` sha256 `13d565953691edf55f28845e2d86b415f7b9db5cfc37bc9631aa9bfadeb6be5e`，0755 root:root，101516 字节，mtime 02:18:37，与仓库副本逐字节相同；`xq-proxy.service` `bb58a34d…`，0644 root:root，mtime 02:18:37；`xq-proxy-boot.service` `5c71563b…` 和 `~/.config/xq/proxy.bash` `7497fe2c…` 未变 |
| 核心单元 | `active (running)`，自 02:18:43 起，MainPID 175363，`NRestarts=0`，`User=xq-proxy`；`AmbientCapabilities` 和 `CapabilityBoundingSet` 都是 `cap_net_bind_service cap_net_admin cap_net_raw`，`NoNewPrivileges=yes`，`NeedDaemonReload=no`，`UnitFileState=disabled`。核心进程 UID/GID 999/988，CapInh、CapPrm、CapEff、CapBnd、CapAmb 都是 `0x3400`（即这三项能力），`NoNewPrivs` 为 1 |
| 启动复位单元 | `UnitFileState=enabled`（`WantedBy=multi-user.target`，`RemainAfterExit=yes`），当时为 `inactive (dead)`、`Result=success`：02:18:15 被升级前的 OFF（2026-11-14 控制器）停止，下次启动照常运行。系统运行期间手动启动它会让新 `boot-off` 拒绝、单元失败，所以不要这样做；第 5 步的重启中它照常运行，见“验收（03:17–03:23）” |
| DNS 入口 | `ss -H -l -n -e -t -u sport = :40`：`127.0.0.1:40` 上 TCP `LISTEN` 和 UDP `UNCONN`，uid 999，两个 socket 的 inode 都在 `/proc/175363/fd` 中，即由核心 MainPID 持有；它是唯一持有者由 `status` 退出 0 间接证明（控制器只在 MainPID 独占时认为入口完整）。`1053` 无监听；`net.ipv4.ip_unprivileged_port_start = 1024` |
| 策略路由与路由表 | IPv4 `18400 iif xq-tun lookup main`、`18401 uidrange 999-999 lookup main`、`18402 lookup 20260`，IPv6 `18402`；表 `20260` 的 IPv4 为 `default dev xq-tun scope link` 和 `blackhole default metric 32760`，IPv6 为 `unreachable default dev lo metric 1024`；`xq-tun` 只有 `172.30.255.1/30`，已启用，`/proc/sys/net/ipv6/conf/xq-tun/disable_ipv6` 为 1 |
| 防直连规则 | `nft --stateless list table inet xq_proxy` 的 sha256 等于 `state.json` 的 `guard_digest`；用已安装控制器的 `guard_source()` 按记录重算，等于 `state.json` 的 `guard_source`，即规则状态为 `full`（本版本生成的完整形态）。五条链共 26 条规则：raw 优先级的 `dns_zone_output`（含源端口 40、`meta skuid != 999` 的 drop）、mangle 优先级的 `core_mark`、nat 的 `dns_nat_output`（`dnat ip to 127.0.0.1:40`）、filter 的 `output`（含三条核心连接标记放行）和 `forward`。nft 把 ICMP 载荷匹配显示为 `@th,240,16 0x28`，标记显示为 `0x04000000`、`0x02000000` |
| 核心配置 | `/etc/xq-proxy/sing-box.json` 与已安装控制器按记录生成的配置逐字节相同；`running_config_digest`、`running_core_digest` 分别等于该文件和 `/usr/bin/sing-box` 的 sha256 |
| 状态文件 | `phase` 为 `active`，`dns_active` 为 true，`dns_port` 40，`dns_zone` 20262，`dns_mark` 33554432，`uid` 999，`host` `172.21.32.1`，`interface` `eth0`，`port` 4066，`resolver_before` 为指向 `/mnt/wsl/resolv.conf` 的符号链接 |
| `status` | `sudo /usr/local/sbin/xq-proxyctl status` 退出 0 |
| resolver | 仍是 WSL 的链接 → `/mnt/wsl/resolv.conf`，链接时间 02:17:57：WSL 在 2026-11-14 控制器 ON 期间、升级前的 OFF 之前又重建了一次（原因不明）；新控制器没有改动它 |
| conntrack 与其他 | 02:21 zone `20262` 有 4 条；DNS 映射为 `mark=33554432 zone=20262`，核心到 Karing 的连接带 `mark=67108864`（`0x04000000`）。之前隔离命名空间测试留下的 `dummy0`（DOWN，无地址）仍在 |

02:18:44 之后核心没有重启（02:55 时 MainPID 仍为 175363，`NRestarts` 为 0），下面各份计数快照之间规则没有重载（表句柄都是 15），也没有计到被拒的非核心 socket。

### 实测：防直连计数（02:23:25–02:33:42）

方法（只读）：t0 02:23:25、t1 02:23:55（t0 后 30 秒）、t2 02:33:42（t1 后 587 秒）各取一次 `nft --handle list table inet xq_proxy`（三份的表句柄 15 和全部规则句柄相同，期间没有重载）、`nstat -az TcpExtTCPAbortOnTimeout TcpRetransSegs` 和 conntrack 计数。t0 之后立即向 `10.255.255.254:53` 发 10 次 TCP DNS 查询，客户端先关闭，都在约 0.1 秒内得到应答；客户端在 TIME_WAIT 中发出的最后一个 ACK 没有 socket 属主，正是 2026-11-27 被 `th dport 53` 那条拒绝的包。

| 规则（除注明外在 `output` 链） | ON 装表 → t0 | t0 → t1（30 秒） | t1 → t2（587 秒，测试连接在此期间收尾） | t2 累计 |
| --- | --- | --- | --- | --- |
| `dns_zone_output` 的 `th sport 40 meta skuid != 999 drop` | 0 | +0 | +0 | 0 |
| `th dport 53 oifname != "xq-tun" reject` | 0 | +0 | +0 | 0 |
| `meta skuid != 999 reject` | 0 | +0 | +0 | 0 |
| 核心连接标记放行：`eth0` → `172.21.32.1` tcp/4066 | 8 | +1 | +18 | 27（都是 52 字节纯 ACK） |
| 核心连接标记放行：UDP / 相关 ICMP | 0 / 0 | +0 / +0 | +0 / +0 | 0 / 0 |
| 核心 UDP 放行（`meta skuid 999 … udp`） | 9 | +1 | +17 | 27（每个 86 字节 = IP/UDP 头 28 + SOCKS5 UDP 头 10 + NTP 48） |
| 末尾 `reject` | 1（48 字节） | +0 | +0 | 1 |
| 源端口 40 的应答放行（核心的 DNS 回答） | 32 | +54 | +52 | 138 |
| `oifname "lo" accept` | 32 | +64 | +52 | 148 |
| `forward` 链（三条） | 0 | +0 | +0 | 0 |

- **TCP DNS 收尾**：`th dport 53` 那条到 t2 仍为 0；`TcpRetransSegs` 三次都是 4，`TCPAbortOnTimeout` 都是 0（02:47:58 仍为 4 和 0；02:47:58 到 02:55:20 之间 `TcpRetransSegs` 变为 5，来源不明）。对照 2026-11-27 16:37（2026-11-14 控制器）：只有 2 条 TCP DNS 连接（发往 `10.255.255.254:53` 和 `127.0.0.53:53`），就让这条规则拒绝了 10 + 10 个纯 ACK（每次应答 sing-box 重传的 FIN，间隔从 0.21 秒倍增到 28 秒）；同一批发往 53 端口的 TCP 查询共 4 个（另 2 个发往公共 DNS 地址，它们的收尾 ACK 按推断进了 TUN），`TCPAbortOnTimeout` 0→4，每条连接一次。
- **收尾的时间**：客户端关闭后，核心（sing-box）要过约 48 秒到 1 分钟以上才关闭被接管的 TCP DNS 连接。02:25:59 列出的 zone `20262` 有 `11 flow entries`：10 条测试流为 TIME_WAIT（`[ASSURED] mark=33554432 zone=20262`，原方向 `10.255.255.254:5xxxx → 10.255.255.254:53`，回复方向源为 `127.0.0.1:40`），120 秒的超时还剩 14 秒；另 1 条是普通 UDP 查询。由此推出这些流约在 02:24:13 进入 TIME_WAIT，即查询后约 48 秒、在 t1 之后，所以收尾的证据是 t2 的数值。02:45 另测 3 次时，客户端在 FIN-WAIT-2 等到 60 秒超时也没收到核心的 FIN。这没有造成重传或中止，无害；但测量 TCP DNS 的收尾至少要等 2 分钟再取快照。
- **为什么不再被拒**：测试流在 zone `20262` 中走到 TIME_WAIT，说明 conntrack 在 DNS zone 里看到了客户端那个没有 socket 的最后一个 ACK（它把 LAST_ACK 的条目推进到 TIME_WAIT）。2026-11-14 的规则下这个 ACK 不进 DNS zone：conntrack 只在 zone 0 看到它，查不到映射、不做改写，随后它被 `th dport 53` 那条拒绝，zone `20262` 中的映射停在 LAST_ACK，sing-box 一再重传 FIN。
- **核心连接标记**：核心到 `172.21.32.1:4066` 的连接在 conntrack 中带 `mark=67108864`（ESTABLISHED 和 TIME_WAIT 都有）。按规则顺序，只有没有可用 socket UID 的包会走到这条放行（核心自己的 socket 在前面已放行，其他 UID 在前面已被拒），所以这 27 个是核心连接没有属主的收尾 ACK，以前它们会落到末尾 reject。27 个核心 UDP 包（经 SOCKS5 中继的 NTP）与 27 个收尾 ACK 一一对应，符合 2026-11-27 查明的来源（timesyncd 轮询 → UDP ASSOCIATE → 约 10 秒后核心关闭控制连接）；“同一来源”是推断。UDP 和 ICMP 两条标记放行没有命中；其他 UID 借不到这个标记，只由隔离命名空间测试证明。
- **源端口 40 的应答身份**：drop 规则已加载、计数为 0，同时放行了 138 个核心的应答，没有误伤；它的拦截效果没有被触发（没有别的程序应答），只由隔离命名空间测试证明。
- **末尾 reject**：ON 以来恰好 1 个包（48 字节，t0 之前），之后 617 秒内为 0；对照 2026-11-27（2026-11-14 控制器）7 分钟 84 个（约每分钟 12 个），其中 77 个是核心 TIME_WAIT/孤儿 socket 从 `172.21.38.15` 发往 `172.21.32.1:4066` 的纯 ACK。那 1 个包：`/proc/net/dev_snmp6/xq-tun`（设备 02:18:43 新建）显示 `Ip6OutRequests 1`、`Ip6OutTransmits 0`、`Ip6OutDiscards 0`、`Icmp6OutMsgs 0`（02:32–02:55 不变），即有 1 个 IPv6 包在本机输出路径上被拒、没有发出去；48 字节 = IPv6 头 40 字节 + 8 字节，正是不带链路层地址选项的路由器请求（RS；TUN 没有链路层地址，`eth0` 的 RS 为 56 字节，MLDv2 报告至少 76 字节）。`xq-tun` 是 NOARP、`addr_gen_mode` 3、`accept_ra` 1：链路本地地址跳过 DAD，内核立即为它生成 RS，早于 attach 关闭它的 IPv6（attach 先核对 DNS 入口和防直连规则，再轮询设备并关闭 IPv6）。这是按计数做的高可信推断，没有抓包。包在本机被拒，目的地是组播，不是泄漏。03:20:14 的核心启动后（验收中最后一次 ON，新装的规则表）复查结果相同：末尾 reject 1 个、48 字节，`xq-tun` 的 `Ip6OutRequests 1`、`Ip6OutTransmits 0`、`Ip6OutDiscards 0`、`Icmp6OutMsgs 0`、`Icmp6OutRouterSolicits 0`。所以核心启动时大约有 1 个 IPv6 包（按大小为 RS）计入末尾 reject（核对过的两次核心启动都是如此）：关闭 `xq-tun` 的 IPv6 没有完全消除这类包。控制器 `attach_routes()` 中 “As soon as the device exists: before the core sets it up, IPv6 never starts on it” 的注释和 `disable_tun_ipv6()` 文档字符串中 “no router or multicast solicitation for the guard to reject” 的说法都不准确，留到下一次修订改正。
- **`eth0` 的 IPv6**：`eth0` 保留 IPv6（只有链路本地地址，`disable_ipv6` 为 0）。`/proc/net/dev_snmp6/eth0` 自本次虚拟机启动以来 `Ip6OutRequests` 25、`Ip6OutTransmits` 13（差的 12 个是 2026-11-14 控制器 ON 期间被拒的），02:34–02:55 不变。它的 RS（退避到约每小时 1 个）和 MLD 仍可能偶尔计入末尾 reject，这次窗口内没有出现。
- **conntrack**：zone `20262` 的条目 t0/t1/t2 为 5 → 17 → 0（测试流已过期）；带核心标记的 15 → 22 → 12；到 Karing 的 TIME_WAIT socket 6 → 13 → 2。

结论：2026-11-27 查明的两类 reject（核心连接的收尾 ACK、被接管 TCP DNS 的收尾 ACK）在这约 15 分钟里没有再出现；末尾 reject 只剩核心启动时 `xq-tun` 的 1 个 IPv6 包（按大小和计数推断为 RS，没有抓包；核对过的两次核心启动都是如此）；`eth0` 自己的 IPv6 控制包仍可能计入末尾 reject。

### 验收（03:17–03:23）

第 5 步按指南第 9 节的顺序做：第 4 步的 OFF 通过后先 ON，再重启发行版（原因见“部署与验收步骤（2026-11-28 已执行）”）。

| 项目 | 时间 | 结果 |
| --- | --- | --- |
| 第 1–2 步：ON、状态 | 02:18:43–44 | 见“升级（upgrade.py）”，通过 |
| 第 3 步：重复 ON | 03:17:29 | `systemctl show -p MainPID --value xq-proxy.service` 在 `xq_proxyon` 前后都是 175363，`NRestarts=0`；ON 输出健康；journal 只记 `on completed: configuration and default DNS healthy; controller 13d565953691`，没有 `attach completed`，即健康的核心没有重启。通过 |
| 第 4 步：OFF | 03:17:40 | `代理状态：已关闭（恢复原网络）`；journal `off completed: owned DNS mappings, routes and guard removed; controller 13d565953691`，systemd 同时停止 `xq-proxy.service`；`xq_proxystatus` 为 OFF，退出 0，没有 `检查异常`（OFF 时它检查核心、规则表、策略规则、表 `20260` 的路由、本功能的 DNS 映射和运行期标记）。这是新 OFF 第一次在宿主上运行。通过 |
| 第 5 步：从 ON 完整重启发行版 | 03:17:57–03:18:47 | 见下。通过 |
| 指南第 9 节：重启后的 OFF 联网检查 | 重新进入后、ON 之前 | `getent ahostsv4 ip.sb` 解析成功；`curl --disable -4 --connect-timeout 5 --max-time 15 https://icanhazip.com` 返回直连出口（不记录）；`sha256sum /usr/local/sbin/xq-proxyctl` 为 `13d565953691edf5…`。通过 |
| 新 OFF 不再停止启动复位单元 | 03:19:53–03:20:15 | 03:19:53–54 ON，03:20:03 OFF，之后 `systemctl is-active xq-proxy-boot.service` 仍为 `active`；03:20:14–15 再次 ON，健康（MainPID 766，`NRestarts` 0）。已核实 |
| 指南第 9 节：第二终端检查 | 03:23:13 | 由 Claude Code 复现，见下 |

第 5 步的经过：

- 03:17:57 `attach completed: TUN routes and local DNS TCP/UDP 40 ready; resolver unchanged`，03:17:58 `on completed: configuration and default DNS healthy; controller 13d565953691`：从干净的 OFF 开启，核心是新进程；`xq_proxystatus` 健康。重启前的 boot_id 为 `854bd91f-3e4d-4bb8-909d-8003b5abd98b`。
- PowerShell 中 `wsl -l -v` 只列出 `Ubuntu Running 2`，然后 `wsl --terminate Ubuntu`。03:18:43 发行版的 systemd 停止全部单元（`xq-proxy.service` 在 ON 状态下被停止，没有执行 OFF），到达 `shutdown.target`，`systemd-poweroff.service` 结束。
- 重新进入后 boot_id 不变，`dummy0` 仍在：WSL 虚拟机和它的网络命名空间都没有重启，重启的只是发行版（发行版的 PID 重新编号，之后的 MainPID 是 766）。因此发行版停止期间，ON 状态的规则表、策略规则 18400–18402、表 `20260` 的黑洞和 unreachable 路由以及 zone 中的条目都留在内核里（核心单元没有 `ExecStop`，停止它不执行 OFF；TUN 随核心消失）。当时没有别的发行版在运行。
- 03:18:47 `xq-proxy-boot.service`（新控制器）记录 `boot-off completed: owned DNS mappings, routes and guard removed; controller 13d565953691` 和五行 OFF 状态；单元为 `active (exited)`、`Result=success`，`ActiveEnterTimestamp` 为 03:18:47。即 `SystemState` 门槛在启动过程中放行了它；重新进入后 `status` 没有残留。ON 状态留在内核里的规则和路由由 `boot-off` 清除，这一点是推断：依据是 `boot_id` 不变、`dummy0` 仍在、停止前没有 OFF，以及之后状态干净；发行版停止期间无法列出内核状态，完成日志不论有没有残留都是同一句。按这个推断，“带内核残留的启动复位”路径是第一次在宿主上运行：之前的三次完整启动都是 2026-11-14 控制器下的虚拟机冷启动。
- 重新进入后先不 ON：`xq_proxystatus` 为 OFF，退出 0，没有残留；`journalctl -b -t xq-proxyctl | grep boot-off` 列出两行：2026-11-27 19:58:40 旧控制器那一行（不带后缀，属于同一次虚拟机启动）和 03:18:47 带 `controller 13d565953691` 的这一行。
- `/etc/resolv.conf`：WSL 在 03:18:57（发行版启动时）重建了链接，仍指向 `/mnt/wsl/resolv.conf`，控制器没有改动它。到此观察到的重建共四次：2026-11-27 16:22:59、20:41:19 和 2026-11-28 02:17:57（都在 2026-11-14 控制器 ON 期间），以及 03:18:57（发行版启动时）。

第二终端检查：用户贴回的输出里没有这一项。03:23:13 由 Claude Code 在新的交互式 Bash（`bash -ic`，与新终端一样经 `~/.bashrc` 加载 `proxy.bash`）中复现：`xq_proxy*` 函数已加载，没有 `*_proxy` 环境变量，`getent ahostsv4 ip.sb` 解析成功；之后只读运行的 `xq-proxyctl status` 仍为 ON 且健康，退出 0，MainPID 仍是 766，即新 shell 没有改变开关。用户也是在重启后新开的终端中恢复这个经 TUN 联网的 Claude Code 会话的。

03:23 的状态：ON，健康，`status` 退出 0；DNS 入口 `127.0.0.1:40` 的 TCP/UDP 属 uid 999；策略规则和表 `20260` 的路由与“部署后只读核对”相同；`xq-tun` 的 `disable_ipv6` 为 1；`/var/lib/xq-proxy/enabled` 存在。`upgrade.py` 列出的验收第 1–5 步和指南第 9 节的检查到此都已完成。

### 仍未在宿主上观察到的

- 新控制器下的虚拟机冷启动：这次重启保留了虚拟机。ON 之后冷启动是更简单的路径（内核里没有残留，只有磁盘上的 ON 标记），2026-11-14 控制器下观察过三次。
- `eth0` 自己的 IPv6 RS、MLD 计入末尾 reject（按规则推断会偶尔发生）。
- 源端口 40 回包身份的 drop 真正拦下别人的应答。
- ON 期间从 Windows 经 WSL IP 访问 WSL 内的服务（已知限制，按路由推断）。
- 下面这些只由离线或隔离测试覆盖，没有在宿主上走过：干净 OFF 下的预检失败、修复式开启、从 ON 状态升级时的入口迁移、`boot-off` 在系统已运行时拒绝（不要在宿主上演练）、规则集被清空后的行为、核心连接标记的 UDP 和 ICMP 放行、普通用户运行控制器时的一行提示、`--rollback` 以及回滚后旧控制器读取新状态文件。

### 备份与回滚

备份 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252` 中是 2026-11-14 版的 `xq-proxyctl`（`6bf4c30a…`）和 `xq-proxy.service`（`c1d5352a…`）、升级时的 `state.json`、`manifest.json` 和 `upgrade.log`。回滚只在干净的 OFF 下执行（改动本机；`XQ_WSL_TUN` 按上文设置，`--install` 最后打印的是同一条命令的绝对路径形式）：

```bash
xq_proxyoff
xq_proxystatus    # 应返回 0：已关闭，没有残留
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --rollback /var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252
```

它放回 `6bf4c30a…` 和 `c1d5352a…` 并执行 `daemon-reload`，`state.json` 保持现状；它把自己的输出写成备份目录中的 `upgrade.log`，覆盖安装时的记录，需要保留时先复制出来。回滚依赖仓库中的 `upgrade.py`：确定不再回滚之前，保留这个备份目录，也不要删改仓库中的 `upgrade.py`。回滚之后的情况见上面的“回滚”。

## 2026-11-27 只读核对

2026-11-27 在 ON 状态下核对了本机。需要 root 的读取（`nft list`、`conntrack -L`、`ss -p`、读取 `state.json`、计数采样和只读抓包）由用户授权的 sudo 完成；没有切换开关，没有改动规则、路由、服务或已安装文件。下文的重启和每次 ON 都是用户自己执行的。

| 项目 | 核对结果 |
| --- | --- |
| 控制器 | `/usr/local/sbin/xq-proxyctl` sha256 `6bf4c30a…`，root:root 0755，32541 字节，mtime 2026-11-14 20:01:03，即本页记载的 2026-11-14 版本 |
| 单元 | `xq-proxy.service` `c1d5352a…`、`xq-proxy-boot.service` `5c71563b…`，与 2026-11-14 备份和仓库当时的副本相同；只启用 `xq-proxy-boot.service`，`xq-proxy.service`、`nftables.service` 和发行包自带的 `sing-box.service` 都是 disabled；没有 xq 相关 timer |
| 用户入口 | `~/.config/xq/proxy.bash` `7497fe2c…`，由 `~/.bashrc` 第 123–126 行加载；环境里没有 `*_proxy` 变量 |
| 软件包 | sing-box 1.14.4（deb，2026-11-13 21:19:41 安装；`/usr/bin/sing-box` sha256 `fe23d700…`，`dpkg -V` 无差异，含 `with_gvisor`）；conntrack `1:1.4.8-1ubuntu1`（2026-11-14 19:56:21 安装）；nftables 1.0.9；系统未装 iptables |
| 核心进程 | 以 `xq-proxy`（UID 999、GID 988、`/usr/sbin/nologin`）运行，ambient 能力只有 `CAP_NET_ADMIN`、`CAP_NET_RAW`，`NoNewPrivileges=1`；没有 NOPASSWD 的 sudo 规则 |
| 生成的配置与规则 | `/etc/xq-proxy/sing-box.json` 每次 ON 重写，与已部署控制器 `config()` 的输出逐字节相同（sha256 `ba089442…`）；`nft --stateless list table inet xq_proxy` 的摘要等于 `state.json` 的 `guard_digest`（`bd751303…`） |
| 状态文件 | `/var/lib/xq-proxy` 0700，`enabled`、`state.json` 0600；`/run/xq-proxy-enabled` 0644；`/run/lock/xq-proxy.lock` 存在 |
| 仓库 | 当时 `WSL_TUN` 的 `sha256sum -c SHA256SUMS` 21/21 OK；`VPS_TUN` 中的 WSL 副本除刻意精简的 `scripts/xq-proxy/README.md` 外与 `WSL_TUN` 相同 |
| 离线测试 | 仓库当时的 2026-11-15 修订 77 项全过；同一套件对已部署控制器运行时 35 failures、11 errors，都落在 2026-11-15 专属的用例上，符合预期 |

ON 期间的行为与本页一致：resolver 保持 WSL 原样；发往 `10.255.255.254`、`127.0.0.53` 和公共 DNS 的 IPv4 UDP/TCP 查询都由代理 DoH 作答，回复源地址还原为被查询的服务器；AAAA 为空（`ipv4_only`）；绑定 `eth0` 的 HTTPS 和 DNS、IPv6 都在本地被拒；策略路由、IPv6 阻断和 conntrack 映射（`zone=20262`、`mark=33554432`）与上文相同。

### 部署后的完整启动

journal 中，部署（2026-11-14 20:01）之后有三次完整发行版启动，上一个启动周期都在 ON 状态下正常关机结束：

| 启动 | 上一个启动周期结束 | `boot-off` 完成（早于用户会话） | 之后由用户手动 ON |
| --- | --- | --- | --- |
| 2026-11-15 06:21:27 | 2026-11-15 03:20:21 | 06:21:27 | 06:22:06 |
| 2026-11-27 16:10:19 | 2026-11-15 08:09:21 | 16:10:20 | 16:11:34 |
| 2026-11-27 19:58:40 | 2026-11-27 19:52:28（`systemd-poweroff`，`xq-proxy.service` 正常停止） | 19:58:40 | 19:59:12 |

每次 `boot-off` 的 `xq-proxyctl` 日志都是 `boot-off completed: owned DNS mappings, routes and guard removed` 和 `代理状态：已关闭（恢复原网络）`；每次手动 ON 都是 `on completed: configuration and default DNS healthy`。

能写下的结论只到这里：完整启动后由 `boot-off` 复位为 OFF、随后手动 ON 正常，已观察三次。指南第 9 节要求的 OFF 时联网检查（`getent`、`curl`）和第二终端检查没有记录，所以不写成“重启验收已完成”，留到部署 2026-11-27 修订后一并补做（2026-11-28 已补做，见“2026-11-28 部署与验收”）。另外，2026-11-15 08:05 提交的 `WSL_TUN/README.md` 写着“尚未实际新建 WSL 会话或完整重启”，`scripts/xq-proxy/README.md` 写着“实际新建 WSL 会话和完整发行版重启尚未执行”，写入时 06:21 的完整启动已经发生。

### ON 期间 WSL 重建 resolver

2026-11-27 16:22:59 和 20:41:19，WSL 两次在 ON 期间重新创建了 `/etc/resolv.conf` 链接（都仍指向 `/mnt/wsl/resolv.conf`；journal 中没有相关记录，原因不明）。第一次之后 16:23:40 的 `status` 仍为健康，之后的 DNS 实测也都成功；第二次之后 DNS 解析同样照常（2026-11-28 实测）。这是 2026-11-14 验收中“模拟 WSL resolver 重建”的真实发生，印证了 2026-11-14 修复不改写 resolver、在网络层接管 DNS 的设计。

> 2026-11-28 注：之后又观察到两次重建，都仍指向 `/mnt/wsl/resolv.conf`：02:17:57 在 2026-11-14 控制器 ON 期间（原因同样不明；18 秒后用户执行升级前的 OFF），03:18:57 在重启后发行版启动时。新控制器同样不改动该链接（依据链接的修改时间：02:18:44 的 ON 之后仍是 02:17:57，03:19:54 和 03:20:15 的 ON 之后仍是 03:18:57；attach 日志末尾的 `resolver unchanged` 是固定文字，不是核对结果），之后的 ON 和默认 DNS 探测都正常，见“2026-11-28 部署与验收”。

### 防直连 reject 计数的来源

`output` 链末尾那条 `counter reject` 在正常运行时也会增长（约每分钟 12 个）。来源已经查清，不是泄漏：

- 主要是核心主动关闭到 Karing（`172.21.32.1:4066`）的连接后，内核以 TIME_WAIT 或孤儿 socket 补发的最后一个纯 ACK。这个包没有 socket 属主，不匹配 `meta skuid 999` 的放行规则，经 `eth0`（核心出站绑定 `eth0`）发出时被最后一条 reject 丢弃；每条连接约 6 个，Karing 随之重传 FIN（抓包：重传 5 次，本机没有 ACK 发出）。主要触发者是 systemd-timesyncd 的 NTP 轮询：它经 TUN 走 SOCKS5 UDP ASSOCIATE，约 10 秒后核心关闭这条控制连接。
- 少量是 `eth0`、`xq-tun` 的链路本地地址发出的 IPv6 RS、MLD、NS。

TCP DNS 也有一处收尾被拒：客户端先关闭被改写的 TCP DNS 连接时，它在 TIME_WAIT 中发出的最后一个 ACK 没有属主，不进 DNS zone，也就不被还原，命中 `th dport 53 oifname != "xq-tun"` 那条 reject（实测该规则计数 0→20，即 2 条连接各 10 个；同一批 4 个发往 53 端口的 TCP 查询让 `TcpExt TCPAbortOnTimeout` 0→4）。查询本身已经得到应答。

2026-11-27 修订用核心连接标记、让没有 socket 的 53 端口包也进 DNS zone、关闭 `xq-tun` 的 IPv6，分别针对这几类，见“2026-11-27 修订（2026-11-28 部署到本机）”。

> 2026-11-28 注：部署后在本机实测（见“2026-11-28 部署与验收”）：核心连接的收尾 ACK 和被改写 TCP DNS 的收尾都不再被拒，前者由核心连接标记放行，后者进入 DNS zone，`th dport 53` 那条保持 0，ON 后约 15 分钟内末尾 reject 只计 1 个。IPv6 控制包没有完全消除：核对过的两次核心启动（02:18:43、03:20:14）后，末尾 reject 都多了 1 个 48 字节的包，按大小和 `xq-tun` 的 IPv6 计数推断（没有抓包），是内核在 `xq-tun` 的 IPv6 被关闭之前为它生成的 RS，被拒绝、没有发出；`eth0` 保留 IPv6，它自己的 RS、MLD 仍可能偶尔计入末尾 reject（这次没有观察到）。

### 其他观察

- 普通用户直接运行 `/usr/local/sbin/xq-proxyctl status`（不加 sudo）会打印 `Use sudo …` 后跟 `PermissionError` 回溯，并在 journal 留下 `controller failed: Use sudo xq-proxyctl on|off|status`（16:18:29 有一条），网络不受影响。2026-11-15 修订相同，2026-11-27 修订已修。
- 直接发往 systemd-resolved stub `127.0.0.53:53` 的查询也被接管到代理 DoH，因此得不到 resolved 本地合成的名称：`_gateway` 和本机主机名返回 NXDOMAIN，而 `resolvectl query _gateway`（经 D-Bus，不走 53 端口）仍返回 `172.21.32.1`。glibc 按 `hosts: files dns` 查询，主机名由 `/etc/hosts` 解析，实际影响小。
- 互操作关闭后，`wsl-pro.service`（Ubuntu Pro for WSL）因找不到 Windows 用户目录每 20 分钟失败一次，OFF 时同样如此，与 TUN 无关。
- `tests/netns-check.py` 在每次启动后第一次运行时，可能因自动加载 dummy 内核模块在宿主留下未启用、无地址的 `dummy0`（不影响流量）。2026-11-27 17:40 出现过，19:58 的完整启动后消失；之后再运行测试又出现（21:12 和 11-28 00:29 的只读记录中都在）。原本没有时可用 `sudo ip link del dummy0` 删除（会改动宿主的网络接口，须由用户在自己的终端执行）。

## 仓库控制器 2026-11-15 修订（未部署，已被取代）

> 2026-11-27：这一修订没有部署，仓库现在是取代它的 2026-11-27 修订（保留下面两处行为变化），见“2026-11-27 修订（2026-11-28 部署到本机）”。本节其余内容是 2026-11-15 的记录。

| 版本 | SHA256 | 状态 |
| --- | --- | --- |
| 2026-11-14 版本（本机 `/usr/local/sbin/xq-proxyctl`，2026-11-14 20:01 至 2026-11-28 02:18） | `6bf4c30a0fd4e5bb42d519aa7ddf586a09ebd1fe2ed65eec55d8b6a136880708` | 2026-11-14 20:01 部署；2026-11-15、2026-11-27 只读核对未变；2026-11-28 被 `upgrade.py` 换成 2026-11-27 修订 |
| 2026-11-15 修订的 `WSL_TUN/scripts/xq-proxy/xq-proxyctl`（提交 `eefad40`） | `73c988924fb669fa28512e2b0153d7e996c5a3708105dbc4311ae8ace282e1f3` | 没有部署；已被 2026-11-27 修订取代 |

修订依据是 2026-11-15 的复核，记录在 `/home/chris/tun-diagnostics/review-2026-11-15/`。防直连与 DNS 接管规则、两个 unit、`proxy.bash` 和状态文件格式没有变化，行为变化有两处：

- **干净 OFF 的开启前预检。** 没有 ON 标记，也没有任何残留（核心、`inet xq_proxy` 表、旧版 TUN resolver、保留优先级上的策略规则）时，ON 先完成只读检查、resolver 预检（可读、至少一个 IPv4 nameserver）、以 `xq-proxy` 用户做 Karing 握手，并用 `sing-box check` 校验候选配置，全部通过才写状态和 ON 标记、安装防直连规则。任一步失败时系统与执行前相同，报错以 `；未改变网络` 结尾并写明原因（例如 `Karing 172.21.32.1:4066 SOCKS5 握手失败：…`），不提示执行 OFF。已是 ON 或存在残留时顺序不变：先装回防直连规则再握手，失败不撤除保护。
- **旧 DNS 备份只用于迁移。** resolver 不是旧版 TUN resolver 时，ON、重复 ON、OFF 和 `boot-off` 不再因为失效的旧基线而失败，状态也不把它报告为异常；resolver 仍是旧版残留时照旧从严，无法核实就拒绝并保留防直连规则。

验证范围：离线回归测试 77 项通过，其中针对这两处的用例对当时已部署的控制器（2026-11-14 版本）运行时失败；另在无特权的一次性网络命名空间中用真实内核演练了这些行为（只映射一个 UID，systemd、核心和 Karing 为替身），演练脚本和输出没有纳入仓库。规则未变的 `tests/netns-check.py` 已以 root 在两份副本上运行，5 组均为 PASS。**这一版本没有在本机宿主执行过 ON/OFF**；修订过程没有改动本机的网络、规则和已安装文件。部署是单独的后续步骤，部署后需要重做宿主验收。各步骤的顺序见 [脚本说明](../WSL_TUN/scripts/xq-proxy/README.md)。

## 2026-11-14 故障与修复验收

19:27:48 用户执行 OFF，19:27:52 再执行 ON，核心正常停止并启动。19:33:41，resolver 又成为 WSL 默认链接，DNS 地址为 `10.255.255.254`。该地址命中 local 路由表、走 `lo`，因此原 guard 在 DNS 进入 TUN 前拒绝请求。

19:45–19:49 宿主对照确认：默认 DNS 的 GitHub、Google 查询被拒绝，curl 返回 `Could not resolve host`；显式 TUN DNS 查询正常，使用解析结果访问两个网站均 HTTP 200，Karing SOCKS 对照也均 HTTP 200。核心保持运行、自动重启次数为 0。因此本次复现的直接故障点是系统 DNS 路径。此前 Karing 上游连接超时属于另一条日志线索，不能与这次 DNS 阻断混为一谈。

20:01 部署后的验收结果：

| 测试 | 当前记录 |
| --- | --- |
| 临时网络命名空间：WSL DNS、loopback stub、普通 DNS 的 TCP/UDP 接管 | 通过 |
| DNS 源端口复用、身份切换、客户端源端口 53、同 UDP socket ON/OFF | 通过，包含核心 UID 的防直连限制 |
| 宿主默认 DNS | 真实 `chris` 用户经 `10.255.255.254` 发起 UDP、TCP 查询均成功 |
| 宿主 GitHub/Google HTTPS | 真实 `chris` 用户普通 curl，禁用应用代理变量，两者均 HTTP 200 |
| 重复 ON | 核心 PID `9824` 不变 |
| 模拟 WSL resolver 重建 | 在 Linux 中替换为相同 WSL 符号链接后，默认 UDP/TCP DNS 和两个网站继续成功，核心 PID 不变 |
| 核心停止时保持防直连，恢复后 DNS 可用 | stop 核心后访问 `https://1.1.1.1` 失败，guard 仍在；执行 ON 后默认 DNS 成功 |
| OFF 恢复原网络 | 默认 Windows DNS 查询成功，自有 nft 表消失；隔离测试验证 DNS 映射清理与同 socket 复用 |
| OFF 后再次 ON | 默认 UDP/TCP DNS、GitHub/Google HTTPS 再次通过，最终状态 ON |
| 无关配置 | 无关 nft 表、策略规则及 `/etc/wsl.conf` 前后不变 |
| 实际新建 WSL 会话、完整 WSL 重启 | 当时未执行；resolver 替换模拟不能等同这两项验收。之后的三次完整启动和 WSL 真实重建 resolver 见“2026-11-27 只读核对”；2026-11-27 修订的完整重启和第二终端检查见“2026-11-28 部署与验收” |

证据目录：`/home/chris/tun-diagnostics/2026-11-14/`，宿主部署与验收原始输出为 `deployment.txt`。本次备份：`/var/backups/xq-wsl-dns-20261114-195618/`。

修复后，仓库控制器与 `/usr/local/sbin/xq-proxyctl` 的 SHA256 一致：

```text
6bf4c30a0fd4e5bb42d519aa7ddf586a09ebd1fe2ed65eec55d8b6a136880708
```

上面的 PID 和校验值用于本次验收追溯，不是其他机器必须使用的固定值。

> 2026-11-15：以上是 2026-11-14 部署时的核对，本机已安装的控制器仍是这个校验值。仓库控制器此后已修订，不再与它相同，见“仓库控制器 2026-11-15 修订（未部署，已被取代）”。
>
> 2026-11-27：只读核对时本机控制器仍是这个校验值；仓库现在是 2026-11-27 修订，见“2026-11-27 修订（2026-11-28 部署到本机）”。
>
> 2026-11-28：本机控制器已由 `upgrade.py` 换成 2026-11-27 修订（`13d565953691…`），这个校验值的文件留在备份 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252`。

## 2026-11-13 历史验收

下表记录初次部署时的旧实现，验收结束保持 ON；其中“ON 改写 resolver、OFF 恢复链接”已经由 2026-11-14 修复替代。当时原 `/etc/resolv.conf` 是指向 `/mnt/wsl/resolv.conf` 的符号链接，ON 只替换发行版自己的链接入口，不写穿共享目标。

| 测试 | 结果 |
| --- | --- |
| 离线网络命名空间中的 nft 拒绝规则 | 通过 |
| 去掉所有应用层代理变量，并使用 curl 的 `--proxy '' --noproxy '*'` | 在 TUN 和 guard 已启用的条件下，出口仍为 `179.255.139.228`，识别为 US |
| DNS UDP 查询 | 已被接管并通过代理 DoH 查询成功 |
| 普通 UDP STUN | 转发成功 |
| 停止核心，再强制绑定物理接口访问 HTTPS | guard 仍在，curl 失败，退出码 7；随后恢复核心并重新附加路由 |
| OFF 恢复原状态 | 在额外保护规则下测试，原 resolv.conf 符号链接恢复，自有策略规则移除；之后恢复 ON |
| 重复 ON | 核心 PID 不变 |
| 普通 `chris` 用户交互 Bash | 正确加载开关，公网 IP 查询成功 |

这些历史测试没有发出不受保护的公网直连请求，也没有调用 Windows 程序。忽略应用代理变量的测试是在网络层接管和直连阻断均生效后执行的，不属于关闭保护后的直连对照。

### 改为完整启动默认 OFF

初次部署时，启动服务会在开机时恢复已保存的 ON。用户随后确认：Ubuntu/WSL 完整启动默认 OFF，同一环境中新开终端不改变既有开关，不需要 5 秒重试或自动恢复 ON。启动服务因此改为一次性执行 `boot-off`，没有安装健康定时器。变更前备份为 `/var/backups/xq-proxy-before-default-off-b7ics53n`，过程见[操作记录](2026-11-13-操作记录.md)第 14 节。

| 测试 | 结果 |
| --- | --- |
| 完整启动所用的 `boot-off` 动作 | 已验证 ON 标记清除、核心停止、原 DNS 链接及路由恢复 |
| 新终端保持既有状态 | 分别在 OFF 和 ON 下验证，新终端均不触发开关 |

这两项是在额外防直连规则保护下实际启动复位单元完成的，没有执行完整 WSL 重启。

### 实际 OFF 联网检查

用户反馈新终端 DNS 失败时，日志显示仍是部署前已启动的同一次 WSL 运行，且 TUN 仍处于此前保留的 ON。随后实际执行 OFF，确认 `ip.sb`、`baidu.com` DNS 正常，`http://ip.sb`、`https://www.baidu.com`、`https://icanhazip.com` 返回 HTTP 200，直连出口 `223.73.5.58`；TUN 设备消失，自有策略路由清除。那次处理后保持 OFF；后续用户又手动开启并完成了 [ON 审查](../WSL_TUN/2026-11-13-ON状态复查.md)。以上为用户要求的普通 OFF 联网验收，不是绕过 ON 保护的测试。

### 状态检查与 DNS 恢复改进

> 2026-11-14 更新：本节是旧控制器的改进记录。现行控制器不再把 resolver 改为 TUN DNS，WSL 重建 resolver 也不再报告为异常；下列恢复校验仍保留，用于迁移旧版 resolver 残留和 OFF 前核实恢复基线。

用户授权后已部署下列改进：

- ON 不会把带有本工具管理标记或 `nameserver 172.30.255.2` 的 resolver 保存成原始 DNS。
- 遇到自有残留时优先使用有效旧备份；否则只检查 WSL 原始 `/mnt/wsl/resolv.conf`，不自行猜测公共 DNS。
- OFF 在 ON 标记和主 guard 均丢失时，仍会识别并清理自有 TUN DNS。
- OFF 找不到安全恢复来源时，会在停止工作中的核心或移除保护前报错。
- 普通文件恢复字节及权限，相对链接保留原始链接文本；自引用、循环、失效链接以及指向 TUN DNS 的恢复来源会被拒绝。
- 已正常 OFF 后用户自行修改的普通 DNS 不会被重复 OFF 覆盖。

本次安装前真实状态检查发现：TUN 和 guard 仍在，但 resolver 已变回 WSL 原 DNS。新命令报告了 `ON，但配置异常` 和具体 DNS 问题。手动重新应用 ON 后恢复。此改进会诊断外部覆盖，不阻止外部组件再次修改 resolver，也没有增加自动重试机制。

验证结果：29 项离线回归测试通过；受保护的实际测试确认错误 DNS 和缺失规则返回异常、损坏的 DNS 备份可安全恢复、无标记/guard 的 DNS 残留可由 OFF 清理、再次 ON 不会误保存残留 DNS。验收结束保持 ON，HTTPS 出口 `179.255.139.228`，地区 US。

控制器更新前备份：`/var/backups/xq-proxy-before-dns-reliability-muj3aj8z`。

## 只读检查与恢复命令

`xq_proxystatus`（即 `sudo /usr/local/sbin/xq-proxyctl status`）区分“开关选择了 ON”与“配置完整”。ON 时检查开启是否完成、核心、防直连与 DNS 接管规则（与安装时的摘要比对，并核对是否由本版本生成）、TUN 接口及其 IPv6、策略规则中的接口/UID/路由表、IPv4 默认路由和黑洞、IPv6 阻断路由、物理网卡的 rp_filter、默认 resolver（按 glibc 的读法至少一个 IPv4 DNS，且不是旧版 TUN resolver）、本地 DNS 入口 TCP/UDP 40 由核心独占、端口门槛和核心单元的能力、conntrack、DNS zone 中不属于本功能的条目、核心配置及运行中的配置/二进制版本和当前网关；恢复备份只在 resolver 仍是旧版残留时检查。配置完整时，再向默认 resolver 的 IPv4 DNS 发出一次总时限 4 秒的 UDP 查询（`example.com` A 记录）；该查询同样被接管，经代理 DoH 返回。ON 时配置异常或探测失败都返回退出码 1，正常返回 0；OFF 时检查本功能的残留（核心、规则表、策略规则、表 `20260` 的路由、DNS 映射、运行期标记），干净时返回 0。它不自动修改配置，也没有定时运行。2026-11-14 版本查的是入口 `1053`、每次都检查恢复备份，退出码和输出的差异见“2026-11-27 修订（2026-11-28 部署到本机）”。

ON 且正常时的关键输出如下（2026-11-28 本机的输出即如此），默认 DNS 地址随机器而定：

```text
代理状态：已开启（WSL 全流量）
防直连：已开启
DNS 接管：应用 IPv4 TCP/UDP 53 → 127.0.0.1:40 → 代理 DoH；WSL 继续管理 resolver
配置检查：DNS 入口、接管规则、路由和运行版本正常
默认 DNS 连通性：成功（默认 DNS 10.255.255.254，example.com A）
```

`DNS 接管：` 一行按内核实际加载的规则描述，规则表缺失、被改动或停在只阻断形态时如实改写（2026-11-14 版本是固定说明）。配置异常时逐行显示 `检查异常：…`，并显示 `默认 DNS 连通性：未探测（先修复配置异常）`。配置完整但探测失败时，第一行仍为已开启，随后显示 `配置完整，但默认 DNS 探测失败；请检查上游和服务日志。` 并返回 1，`xq_proxyon` 因此不显示公网出口 IP。OFF 时不显示 DNS 行，也不探测。

日常查看状态：

```bash
sudo /usr/local/sbin/xq-proxyctl status
systemctl status xq-proxy.service --no-pager
systemctl is-enabled xq-proxy-boot.service
ip -4 rule show
ip -6 rule show
ip -4 route show table 20260
ip -6 route show table 20260
cat /etc/resolv.conf
ss -H -l -n -t -u sport = :40
sudo nft list table inet xq_proxy
sudo conntrack -L -f ipv4 --zone 20262
cat /proc/sys/net/ipv6/conf/xq-tun/disable_ipv6
```

ON 时 `/etc/resolv.conf` 仍是 WSL 自己的 resolver（本机为 `nameserver 10.255.255.254`），不是 `172.30.255.2`；`ss` 应显示 `127.0.0.1:40` 的 TCP LISTEN 和 UDP UNCONN；`ip -4 route show table 20260` 有 `default dev xq-tun` 和 `blackhole default metric 32760`，`ip -6 route show table 20260` 为 `unreachable default`；nft 表含 `dns_zone_output`、`core_mark`、`dns_nat_output`、`output`、`forward` 五条链；conntrack 列出的 DNS 连接带 `zone=20262`，标记含 `0x02000000` 位（通常显示为 `mark=33554432`）；核心到 Karing 的连接不在这个 zone 中，它们在 conntrack 里带 `mark=67108864`（`0x04000000`）；最后一条命令输出 `1`。OFF 后 nft 表不存在，`40` 没有监听，表 `20260` 没有路由，zone `20262` 中没有本功能的 DNS 连接。

2026-11-28 升级后本机 ON 时的核对与上一段一致；03:17:40 的 OFF 之后 `xq_proxystatus` 退出 0（按控制器的残留检查，没有规则表、策略规则、表 `20260` 的路由和本功能的 DNS 映射），见“2026-11-28 部署与验收”。2026-11-14 版本查的是 `sport = :1053`，nft 表只有四条链（没有 `core_mark`），表 `20260` 没有黑洞。

核心未工作时先看日志：

```bash
journalctl -u xq-proxy.service -n 80 --no-pager
journalctl -u xq-proxy-boot.service -n 80 --no-pager
journalctl -t xq-proxyctl -n 80 --no-pager
```

`xq-proxyctl` 标签记录控制器启停结果、默认 DNS 探测失败和控制器异常；ON、OFF 和 `boot-off` 的完成事件末尾带 `controller <控制器 sha256 的前 12 位>`（本机为 `13d565953691`），用来确认记录来自哪一版控制器；`upgrade.py` 的事件记在 `xq-proxy-upgrade` 标签下。核心的连接错误仍查看 `xq-proxy.service`。日志不可读时使用 `sudo journalctl`。

需要用户明确恢复普通网络时，直接运行以下根控制命令；即使 shell 函数未加载也可使用：

```bash
sudo /usr/local/sbin/xq-proxyctl off
```

不要通过清空全机 nft 规则、清空全机 conntrack 或直接删除所有策略路由恢复网络。控制器只管理自己的表、规则、DNS 映射和备份。

## 备份与迁移

本机各阶段备份：

```text
/var/backups/xq-proxy-before-deploy-yrrosx1p
/home/chris/.bashrc.before-tun-v_jgsv2s.bak
/var/backups/xq-proxy-before-default-off-b7ics53n
/var/backups/xq-proxy-before-dns-reliability-muj3aj8z
/var/backups/xq-wsl-dns-20261114-195618/
/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252/
```

前两项是初次部署前的系统与 `.bashrc` 备份；中间三项依次是改为启动默认 OFF、状态检查与 DNS 恢复改进、2026-11-14 DNS 接管修复之前的备份；最后一项是 2026-11-28 `upgrade.py --install` 的备份（2026-11-14 版本的 `xq-proxyctl`、`xq-proxy.service` 和当时的 `state.json`，以及 `manifest.json`、`upgrade.log`；目录 0700、文件 0600，均属 root），回滚用它，见“2026-11-28 部署与验收”。

可复现文件以 [WSL_TUN/scripts/xq-proxy](../WSL_TUN/scripts/xq-proxy/README.md) 为准，其中首次安装器 `install.py` 按 [从零复现指南](../WSL_TUN/WSL-从零复现指南.md) 使用；[VPS_TUN/scripts/xq-proxy](../VPS_TUN/scripts/xq-proxy/README.md) 保留 WSL 控制器的副本、DNS 修复说明和隔离测试（副本的版本见该目录说明；安装和升级以 WSL_TUN 为准）。2026-11-14 修订以现场较新的控制器为基线，同步 DNS 恢复校验、状态检查和 boot-off 策略，再增加本地 DNS 接管；当时归档控制器与现场一致（“2026-11-14 故障与修复验收”中的 SHA256）。2026-11-15 至 2026-11-28 归档控制器比现场新（先是未部署的 2026-11-15 修订，后是 2026-11-27 修订）；2026-11-28 现场升级到 2026-11-27 修订后，归档（WSL_TUN 和 VPS_TUN 的副本）与现场再次一致，校验值见“2026-11-27 修订（2026-11-28 部署到本机）”。已经装过本方案的机器用 `upgrade.py` 原地升级，不要再次运行 `install.py`；升级前的文件备份在 `/var/backups/xq-proxy-before-upgrade-<UTC 时间>-<随机>`，本机 2026-11-28 的是 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252`。更早的两处归档旧控制器都落后于现场，不能将旧版本覆盖回去。迁移前需安装 conntrack，并核对当前网关、专用 UID、Karing 端口、本地 DNS 端口（`40`，且 `ip_unprivileged_port_start` 大于 40）及保留路由/conntrack 资源，不能直接复制本机动态状态。

修改或迁移控制器前，可先运行离线回归测试，后两项分别演练 `upgrade.py` 和 `install.py`；它们只使用临时文件和模拟命令层，不需要 root 或联网（路径与[从零复现指南](../WSL_TUN/WSL-从零复现指南.md)一致，仓库不在 `~/vpsinit` 时按实际位置调整）：

```bash
python3 -I "$HOME/vpsinit/WIKI/WSL_TUN/scripts/xq-proxy/test_dns_reliability.py"
python3 -I "$HOME/vpsinit/WIKI/WSL_TUN/scripts/xq-proxy/tests/test_upgrade.py"
python3 -I "$HOME/vpsinit/WIKI/WSL_TUN/scripts/xq-proxy/tests/test_install.py"
```

普通 VPS 通常没有 Windows 宿主机网关。它需要显式配置真实 SOCKS5 上游；不要把本机的默认网关探测逻辑照搬为 VPS 的代理地址。

本页没有记录密码、API Key、订阅内容或账号令牌。`WSL_TUN` 与 `VPS_TUN` 目录中的本页副本内容相同，修改时两处同步。
