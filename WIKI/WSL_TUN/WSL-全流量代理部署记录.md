# WSL 全流量代理部署记录

初次部署日期：2026-11-13（America/Los_Angeles）。2026-11-14 20:01 已部署本地 DNS 接管修复，并完成隔离测试及宿主 DNS、HTTPS、重复开关、核心停止和 resolver 重建模拟验收，最终保持 **ON**。当时没有实际新建 WSL 会话或完整重启发行版。此后（截至 2026-11-27）有三次完整发行版启动，每次都由启动复位恢复为 OFF，随后手动 ON 正常；但指南第 9 节要求的 OFF 联网检查和第二终端检查没有记录，因此那一版没有完成重启验收，见“2026-11-27 只读核对”。2026-11-28 02:18 本机用 `upgrade.py` 换成 2026-11-27 修订并开启，03:17–03:23 做完其余验收，`upgrade.py` 列出的第 1–5 步和指南第 9 节检查都已通过（重启的是发行版，WSL 虚拟机没有重启；第二终端检查由 Claude Code 复现），见“2026-11-28 部署与验收”。2026-11-29 00:33 又用 `upgrade.py` 换成 2026-11-28 修订，00:33–00:46 验收（包括 ON 标记在时的一次虚拟机冷启动；冷启动之后的 OFF 联网检查和第二终端检查没有做），见“2026-11-29 部署与验收”。2026-12-11 07:16 再用 `upgrade.py` 从 2026-11-28 修订直接换成修订 F（中间的修订 A 至 E 没有在本机部署过），验收通过，见“2026-12-11 原机器升级到修订 F 与验收”。下文明确区分已验证项目与这些限制。本页记录本机安装、启用和验收过的各个版本；早先的[方案页](WSL-全流量代理方案.md)只代表部署前讨论。

2026-11-15：仓库中的控制器有过一次修订（干净 OFF 的开启前预检、收窄对旧 DNS 备份的依赖），没有部署到本机，已被 2026-11-27 修订取代，见“仓库控制器 2026-11-15 修订（未部署，已被取代）”。

2026-11-27：只读核对了本机，当时已部署的 2026-11-14 文件和哈希与本页记载一致，结果见“2026-11-27 只读核对”。仓库同时完成 2026-11-27 修订（保留 2026-11-15 的两处变化，另把 DNS 入口改为特权端口 `127.0.0.1:40`、在路由表 `20260` 常驻 IPv4 黑洞路由等），当天没有部署；已经装过本方案的机器用新增的 `upgrade.py` 原地升级，不再运行首次安装器。

2026-11-28：本机按此升级，此后运行 2026-11-27 修订（`xq-proxyctl` `13d565953691…`，到 2026-11-29 00:33），验收通过，经过和结果见“2026-11-28 部署与验收”。2026-11-14 版本（本机运行到 2026-11-28 02:18，文件备份在 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252`）的内容都标明版本，作为升级前的记录。两版差异、部署步骤和回滚见“2026-11-27 修订（2026-11-28 部署到本机）”。

2026-11-28 下午：虚拟机两次冷启动（16:26:32、16:27:09），2026-11-27 修订的 `boot-off` 都正常完成，第一次是 ON 标记仍在的情形；16:28:21 用户再次开启。冷启动后 `eth0` 的路由器请求计入了末尾 reject（不是泄漏）。同一天还核实了 Gemini 对已部署修订的 15 条审查意见。见“2026-11-28 下午：冷启动观察与 Gemini 审查”。

2026-11-28 晚：仓库完成 2026-11-28 修订（`xq-proxyctl` `a744affb0ad6…`）：TUN 只接管 WSL 自己的网络命名空间发出的流量，不再接管 Docker 等其他网络命名空间；ON 时私网地址直连，Windows 发起的连接能得到回包；DNS 仍全部接管，另由策略路由兜底；另有核心启动记录、宿主网络命名空间检查、核心单元检查和 `proxy.bash` 退出码等加固。它已实现并通过测试，当晚没有部署（本机仍运行 2026-11-27 修订，2026-11-28 02:18:37 部署，03:23 验收）。

2026-11-29：用户在自己的终端从干净的 OFF 用 `upgrade.py` 升级，00:33:05 换成 2026-11-28 修订（`xq-proxyctl` `a744affb0ad6…`），00:33:16–17 第一次 ON，00:33–00:46 验收：重复 ON 不重启核心、私网直连、Windows 经 WSL IP 访问 WSL 内的服务、新函数的 OFF 返回 0、ON 标记在时的虚拟机冷启动复位为 OFF，之后再次开启。经过、结果和没有做的检查见“2026-11-29 部署与验收”。下文“当前效果”到“nftables 规则集被整体清空”除注明外描述的都是 2026-11-28 修订（本机 2026-11-29 至 2026-12-11 07:16 运行）；2026-11-27 修订（本机运行到 2026-11-29 00:33，文件备份在 `/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9`）和更早版本的内容都标明版本。两版差异、部署步骤和回滚见“2026-11-28 修订（2026-11-29 部署到本机）”。

2026-12-04：在另一台全新安装的 Ubuntu 24.04 WSL2 机器（2026-12-03 由 `install.py` 首次安装 2026-11-28 修订，2026-12-04 完成冷启动 `boot-off` 验收）上完成跨方案第三轮对拍与 **2026-12-04 修订（修订 A）**（`xq-proxyctl` `6b45c3c2b2e1…`、`xq-proxy.service` `a8eeb9fecf95…`、`proxy.bash` `d20218c94525…`）：补齐核心公网 ICMP 拒绝规则（消除 gVisor 栈对不存在公网地址的假 ping 回应）、干净 ON 前经 Karing 验证真实 DoH/TLS 路径、`status` 查询内核实际选路与部署文件权限、区分“不存在”与“命令报错/超时”、`prepare` 校验配置内容与修复式 ON 先校验后写入、消除多次核心 UID 变更的孤儿规则窗口、核心退避自愈（`Restart=always`）、`state.json` 损坏时改名留存并清理、`status --local`/`--fingerprint`、`upgrade.py --rollback` 信号保护，以及新增只读宿主验收脚本 `tests/host-accept.py`。当天通过离线 5 套件、70 个单点变异体（100% 杀死）、隔离命名空间 rootless/root 测试与独立审查后，用 `upgrade.py --install` 部署到该机，并完成 `--rollback` 回滚演练、再升级、核心 `SIGKILL` 自愈和 `host-accept.py` 全项验收，见“2026-12-04 修订（修订 A）与验收”。

2026-12-05：在同一台 WSL2 机器（`workpcchris`）上基于部署后复核实现并部署 **2026-12-05 修订（修订 B）**（`xq-proxyctl` `a77a5d894e08…`、`proxy.bash` `1a42807ada7f…`，两个 systemd 单元不变）：使损坏 `state.json` 的 OFF 恢复凭据跨中断持久化重入、`core_unit_state()` 改用 `systemctl show` 校验 `ActiveState`/`SubState` 杜绝查询出错误判干净 OFF、`status` 与 `host-accept.py` 独立核对 `xq-proxy-boot.service` 启用状态、收紧 `host-accept.py` IPv6 不可达判据、开放普通用户免密码执行 `--fingerprint`/`--quick` 快速核查，并新增 `upgrade.py --list` 只读备份盘点。通过离线 5 套件、20 个单点变异体（100% 杀死）、隔离命名空间 rootless/root 测试及两轮独立审查后，用 `upgrade.py --install` 原地部署并通过 OFF（13 PASS）与 ON（22 PASS）全项只读验收，见“2026-12-05 修订（修订 B）与验收”。

2026-12-09：仓库完成 **2026-12-09 修订（修订 C）**（`xq-proxyctl` `072373a8e6c1…`，两个 systemd 单元和 `proxy.bash` 不变）：损坏 `state.json` 改名留存后的 OFF 先停止 DNS 改写再删映射，`upgrade.py` 的失败记录挡住升级、直到 `--rollback` 核验后收尾，`host-accept.py` 的防直连 TCP 按证据判定（证据不足记 UNVERIFIED）。离线、rootless 命名空间和变异测试通过；当天 15:55 由用户部署到 `workpcchris`，OFF 13 条、ON 22 条 PASS，ON 状态下冷启动后 `boot-off`（`controller 072373a8e6c1`）复位为 OFF，见“2026-12-09 修订（修订 C）与验收”。

2026-12-09 晚些时候：仓库完成 **2026-12-09 修订（修订 D）**（`xq-proxyctl` `51cacb56db50…`、`xq-proxy.service` `db2771ef112a…`，启动复位单元和 `proxy.bash` 不变）：核心从标准输入读配置，`SIGHUP` 不再让它重建 TUN；DoH 预检改发 `POST`；配置中重复的键算偏离；OFF 状态分清“存在残留”和“无法核实”、报告挡住开启的 `xq-tun`，`--quick` 不把别人的路由算作残留；另改了 `upgrade.py --list`、`install.py` 的完成标记、`netns-check.py` 和文档。离线、命名空间（含 root）、变异测试与独立代理审查通过；当天 19:06 由用户部署到 `workpcchris`（备份 `/var/backups/xq-proxy-before-upgrade-20261209T110647Z-41fd7157`），OFF 13 条、ON 22 条 PASS，`SIGHUP` 后核心拒绝重载（`reload service: decode config at stdin`）、路由仍在，ON 状态下重启 WSL（虚拟机冷启动）后 `boot-off`（`controller 51cacb56db50`）复位为 OFF 且 `appendWindowsPath=false` 生效，重启后再 ON 22 条 PASS，见“2026-12-09 修订（修订 D）与验收”。

2026-12-10：仓库完成 **2026-12-10 修订（修订 E）**（`xq-proxyctl` `b326a0d8d087…`，两个 systemd 单元和 `proxy.bash` 不变）：新增 `sudo xq-proxyctl check`（退出码 0 为 ON 且健康，1 为有问题但防直连规则已核实，2 为无法确认没有直连，3 为 OFF，4 为控制锁被占用而跳过）；默认 DNS 探测失败时以核心账号绕过核心、经 Karing 探测上游并复测，判断故障在上游还是在核心（`status --upstream` 单独探测）。离线、命名空间（含 root）与变异测试通过；没有单独部署，改动都在下面的修订 F 中、随它部署，见[脚本说明的“2026-12-10 修订 E”](../WSL_TUN/scripts/xq-proxy/README.md#2026-12-10-修订-e)。

2026-12-10 晚些时候：仓库完成 **2026-12-10 修订（修订 F）**（`xq-proxyctl` `2286fa54b7c1…`，其余文件不变）：在修订 E 之上删掉 2026-11-28 之前的迁移代码（旧版 TUN resolver 的恢复、DNS 入口 1053 → 40 的迁移、旧形态 `18402` 的替换），按指南安装或升级的机器上行为不变。离线、命名空间（含 root）与变异测试通过，差分、回滚和升级演练与修订 E 一致；当天 15:47 由用户从修订 D 直接部署到 `workpcchris`（只替换控制器，备份 `/var/backups/xq-proxy-before-upgrade-20261210T074753Z-3eb17690`），OFF 时 `check` 为 3，ON 时 `check` 为 0、`status --upstream` 为 0、ON 22 条 PASS，重复 ON 不重启核心；ON 状态下重启发行版（内核不变）后，修订 F 的 `boot-off`（`controller 2286fa54b7c1`）删掉 ON 留下的 17 条规则、2 条路由和防直连表，复位为 OFF，随后虚拟机冷启动，重启后再 ON 22 条 PASS；16:50 修订 F 的 OFF 拆掉运行中的 ON 后 OFF 13 条 PASS，再 ON 22 条 PASS，见“2026-12-10 修订（修订 F）与验收”。本页“当前效果”到“nftables 规则集被整体清空”各节描述原机器 2026-11-29 至 2026-12-11 运行的 2026-11-28 修订，其中的迁移只对那一版成立，见[脚本说明的“2026-12-10 修订 F”](../WSL_TUN/scripts/xq-proxy/README.md#2026-12-10-修订-f)。

2026-12-11：原机器（本页 2026-11-13 至 2026-11-29 各节所说的“本机”，America/Los_Angeles 时间）由用户在自己的终端从干净的 OFF 用 `upgrade.py` 从 2026-11-28 修订直接升级到修订 F：07:16:00 `--install` 替换控制器（`a744affb0ad6…` → `2286fa54b7c1…`）、`xq-proxy.service`（`0014f835a338…` → `db2771ef112a…`）和 `proxy.bash`（`b581cc3edfde…` → `1a42807ada7f…`）并执行 `daemon-reload`，启动复位单元不变，备份 `/var/backups/xq-proxy-before-upgrade-20261211T151600Z-aa47182a`。OFF 13 条 PASS、`check` 为 3；07:16:23–24 第一次 ON，22 条 PASS、`check` 为 0；ON 状态下 `wsl --shutdown` 冷启动后，07:17:35 修订 F 的 `boot-off`（`controller 2286fa54b7c1`）完成，重新进入后为 OFF；07:18:18–19 再 ON，22 条 PASS，`check` 为 0、`status --upstream` 为 0，保持 ON。升级前只读运行修订 F 的 `host-accept.py`，2026-11-28 修订的部署在公网 ICMP 一项 FAIL（`ping 203.0.113.1` 收到核心伪造的回应，不是泄漏），升级后这一项 PASS。这是第一次在真机上从 2026-11-28 修订直接升级到修订 F。经过、只读核对和没有做的检查见“2026-12-11 原机器升级到修订 F 与验收”。

另一台全新 WSL 请执行 [从零复现指南](../WSL_TUN/WSL-从零复现指南.md)，安装文件见 [WSL_TUN/scripts/xq-proxy](../WSL_TUN/scripts/xq-proxy/README.md)。本页的 IP、UID、PID、备份名和 ON/OFF 是不同测试时点的记录，不是新机器的固定配置或实时状态。

## 当前效果

> 本节到“nftables 规则集被整体清空”描述本机（原机器）2026-11-29 至 2026-12-11 07:16 运行的 2026-11-28 修订（`a744affb0ad6…`），文中“现在运行的修订”指的也是它。2026-12-11 起原机器运行修订 F（见“2026-12-11 原机器升级到修订 F 与验收”）：策略规则、路由表和防直连规则的形态与这里所写相同（2026-12-11 核对：`output` 链仍是 20 条，策略规则 IPv4 11 条、IPv6 6 条），不同之处是修订 A 至 F 的改动，例如核心配置拒绝公网 ICMP、干净 ON 前的 DoH 预检、核心 `Restart=always` 并从标准输入读配置、`check` 命令和上游探测，见各修订的小节和[脚本说明](../WSL_TUN/scripts/xq-proxy/README.md)。与 2026-11-27 修订（本机运行到 2026-11-29 00:33）相比，它改变了私网地址、Windows 发起的连接、Docker 等其他网络命名空间的处理和 DNS 的路由；只适用于以前版本的内容都标明版本。差异见“2026-11-28 修订（2026-11-29 部署到本机）”，机制细节见[脚本说明](../WSL_TUN/scripts/xq-proxy/README.md)。

公网连接路径为：WSL 程序 → `xq-tun` → Windows Karing 全代理端口 `4066` → Karing 所选节点。私网地址不经 TUN，按主路由表直连（通常经 `eth0`）。

- `xq_proxyon` 接管当前 WSL 网络命名空间中的普通程序、其他终端和后台程序的公网连接，不再仅设置当前 shell 的代理变量。Docker 网桥和其他网络命名空间转发的流量按设计不接管，容器自己设置代理（2026-11-27 修订把它们也送进 TUN）。
- 发往公网的 IPv4 TCP/UDP 经 TUN 转发；应用的 IPv4 TCP/UDP DNS 查询（发往私网 resolver 的也一样）由本地 sing-box DNS 入口接收，再通过 Karing 上游进行 DoH 查询。
- 核心以外的程序发往私网地址（IPv4 `10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.0.0/16`、组播和广播，IPv6 `fc00::/7`、`fe80::/10`、`ff00::/8`）时直连，所以 ON 时 Windows 经 WSL IP 也能访问 WSL 内的服务（2026-11-29 实测）。这也让 Windows 宿主、局域网和容器的任何端口都能直接到达，见“2026-11-28 修订（2026-11-29 部署到本机）”的“已知限制”。
- 发往公网的 IPv6 不支持，明确阻断，不回落到物理接口直连。
- 独立 nftables 规则（以及表 `20260` 常驻的 IPv4 黑洞路由）在代理核心停止后仍阻止公网直连；代理恢复后重新附加路由，DNS 入口随核心恢复。
- `xq_proxyoff` 先拒绝新的 DNS 查询并停止新建 DNS 改写，再停止隧道、清理本功能的 DNS 连接映射并恢复路由，最后移除本功能的防直连规则，恢复原 WSL DNS 路径。
- **每次 Ubuntu/WSL 完整启动默认 OFF**（2026-11-14 版本部署后三次完整启动的日志都是如此，见“2026-11-27 只读核对”；2026-11-27 修订在 2026-11-28 03:18 从 ON 状态重启发行版，03:18:47 的 `boot-off` 同样复位为 OFF，见“2026-11-28 部署与验收”；同日 16:26:32 和 16:27:09 的两次虚拟机冷启动也复位为 OFF，见“2026-11-28 下午：冷启动观察与 Gemini 审查”；2026-11-28 修订下，2026-11-29 00:44 ON 标记仍在时的虚拟机冷启动同样复位为 OFF，见“2026-11-29 部署与验收”；修订 F 下，2026-12-11 07:17 ON 状态下的虚拟机冷启动同样复位为 OFF，见“2026-12-11 原机器升级到修订 F 与验收”），同一个运行环境中新开终端不会改变开关；需要代理时执行 `xq_proxyon`。之后只通过用户手动执行 `xq_proxyon/off` 切换，没有定时检查或自动重试机制。OFF 恢复普通网络，不经过 TUN。初次部署时的开机恢复 ON 设计已经停用。
- 2026-11-29 验收结束时保持 **ON**（虚拟机重启后 00:45:52 再次开启，00:47:49 只读的 `status` 退出 0）；2026-11-28、2026-11-14 的验收结束时同样保持 ON，见各自的记录。2026-12-11 升级到修订 F 的验收结束时也保持 ON（冷启动后 07:18:19 再次开启，07:23 只读的 `check` 退出 0）。当前实时状态请运行 `xq_proxystatus`。

这套控制不改变 Windows 的代理开关，不从 WSL 执行 Windows 程序，也不覆盖管理员主动修改网络规则的行为。Docker 等其他网络命名空间按设计不接管（见上）；独立 WSL 发行版不能仅凭本页假定已被接管。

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

开关需要 Linux `sudo` 权限；没有把密码写入配置或脚本。开关现在固定使用 Karing 全代理端口 `4066`，不再接受旧版 `xq_proxyon 端口` 参数。不要以普通用户直接运行 `/usr/local/sbin/xq-proxyctl`：现在的控制器（2026-11-27 修订起）只打印一行 `xq-proxy: 需要 root 权限：…` 并返回 1，不读状态目录、不写 journal（依据代码和离线测试，本机没有以普通用户运行过这两版控制器）；2026-11-14 版本会打印 `PermissionError` 回溯，并在 journal 留下 `controller failed`。两者都不影响网络。2026-11-28 修订起，控制器在不是宿主（PID 1）的网络命名空间中（例如 `unshare --net`、容器里）或 PID 1 不是 systemd 时什么都不做，打印原因，journal 记 WARNING `controller refused: …`，返回 1。

`.bashrc` 现在加载 `~/.config/xq/proxy.bash`。新函数会清理旧的大小写 HTTP/HTTPS/ALL_PROXY 和 NO_PROXY 环境变量，以免把应用层代理再套进 TUN。2026-11-28 修订改了其中两个函数：`xq_proxyoff` 关闭成功后最后打印 `直连出口 IP：…`，出口查询失败时也返回 0；`xq_proxystatus` 带参数时打印 `用法：xq_proxystatus（不带参数）` 并返回 2。升级前打开的终端里仍是旧函数，`source ~/.bashrc` 或新开终端后才换成新函数。

已经运行的程序不会被改写环境。如果它们仍保留旧的 `16791` 代理地址，需要在清除旧变量后的终端重新启动；只修改另一个终端的变量不能更新既有程序。

## 安装内容

| 项目 | 配套内容 |
| --- | --- |
| 代理核心 | 官方 sing-box `1.14.4` |
| 防火墙与连接跟踪工具 | nftables；2026-11-14 已安装 conntrack 及其库依赖 |
| 专用账号 | 非登录用户 `xq-proxy`，本机 UID `999` |
| 控制器 | `/usr/local/sbin/xq-proxyctl`，由 root 安装管理；2026-11-29 起是 2026-11-28 修订（`a744affb0ad6…`；2026-11-28 02:18 到 2026-11-29 00:33 是 2026-11-27 修订 `13d565953691…`），已装机器用 `upgrade.py` 升级 |
| 核心配置 | `/etc/xq-proxy/sing-box.json` |
| 核心服务 | `xq-proxy.service`，不随开机启动；2026-11-27 修订给核心加了 `CAP_NET_BIND_SERVICE`，用于绑定特权端口 `40`；2026-11-28 修订新增 `ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare`，与 `attach` 一样以 root 执行 |
| 启动复位服务 | `xq-proxy-boot.service`，已启用；每次启动执行一次 `boot-off`，恢复 OFF；只在 systemd 仍在启动时复位，系统已运行时再次启动它会被拒绝（单元失败）；OFF 不再停止它 |
| 持久状态 | `/var/lib/xq-proxy/` |
| ON 标记 | `/var/lib/xq-proxy/enabled` |
| 当前启动周期标记 | `/run/xq-proxy-enabled` |
| 核心启动记录 | `/run/xq-proxyctl/core.json`（目录 0700、文件 0600，都属 root）：核心每次启动前由 `prepare` 写入，`attach` 确认；2026-11-28 修订新增 |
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
| 策略规则优先级 | IPv4 `18388`–`18395`、`18400`–`18402`；IPv6 `18388`–`18392`、`18402` |
| 私网直连范围 | IPv4 `10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.0.0/16`、`224.0.0.0/4`、`255.255.255.255`；IPv6 `fc00::/7`、`fe80::/10`、`ff00::/8`（nft 集合 `lan_v4`、`lan_v6`） |
| nftables 自有表 | `inet xq_proxy` |
| SOCKS5 上游 | 启动时探测的 Windows 网关，端口 `4066` |

上表是 2026-11-29 起本机运行的 2026-11-28 修订的值，部署后核对过的策略规则、集合和路由查询与之一致，见“2026-11-29 部署与验收”。2026-11-27 修订只有优先级 `18400`–`18402`（IPv6 为 `18402`），没有私网直连，其余各行相同。2026-11-14 版本 DNS 入口为 `127.0.0.1:1053`，没有常驻黑洞和核心连接标记，差异见“2026-11-27 修订（2026-11-28 部署到本机）”。

控制器手动管理策略路由，sing-box 的 `auto_route` 关闭，以便由同一个控制器完整恢复自己的规则。本机发出的 53 端口流量进入表 `20260`（IPv6 为不可达），排在私网规则之前；本机发往私网地址的流量、返回 TUN 的流量和专用代理用户使用主路由表；本机发出的其余流量进入表 `20260`，其中 IPv6 只有不可达默认路由。转发的流量（Docker 网桥、其他网络命名空间）按入口设备查询，不匹配这些规则，按主路由表走（2026-11-27 修订的 18402 不限入口设备，它们也进入表 `20260`）。表 `20260` 的 IPv4 除经 `xq-tun` 的默认路由（metric 0）外，还常驻 `blackhole default metric 32760`：TUN 消失或核心停止后，未绑定网卡的 IPv4 停在黑洞，不会落到主路由表直连；绑定了网卡的 socket 不受黑洞约束，由防直连规则挡住。

ON 时，自有 nftables OUTPUT NAT 规则将应用的 IPv4 TCP/UDP 端口 53 查询转交本地 `127.0.0.1:40`（2026-11-14 版本为 `1053`），由 sing-box 的 DNS 入口处理；TUN 内端口 53 接管也保留，处理仍进入 TUN 的 DNS（例如防直连规则表被清空时由策略规则 18388/18389 送进 TUN 的查询）。DoH 使用 `1.1.1.1:443`、TLS 名称 `cloudflare-dns.com`，显式通过 Karing SOCKS5 出站，无需系统 DNS 做启动解析。DNS 改写仅匹配连接原方向，回复不会再次改写，并经反向 NAT 还原为原 DNS 服务器地址；专用核心 UID 不参与应用 DNS 改写。发往私网 resolver 的查询同样被接管，为此本机发出的 53 端口流量由策略规则 18388/18389 查表 `20260`，原因见“2026-11-28 修订（2026-11-29 部署到本机）”的“策略规则与防直连规则”。ON 时应用的 IPv4 DNS 都由这条 DoH 回答，只存在于 Windows hosts 文件或内网 DNS 的名称不能解析，旧版同样如此。

修复版保留 WSL 自动生成 DNS 和 `/etc/resolv.conf` → `/mnt/wsl/resolv.conf` 的原始链接（本机为 `nameserver 10.255.255.254`），正常 ON/OFF 都不改写该文件。只有 resolver 仍是旧版残留（带本工具管理标记或 `nameserver 172.30.255.2`）时，ON 才恢复一次已校验的原 resolver，OFF 也只在这种情况下恢复；之后不再随 ON 或核心重启写入 TUN DNS。新 WSL 会话即使重建链接，查询也会在网络层被接管；OFF 后继续使用原有 Windows DNS tunneling。首次 ON 仍保存原 resolver 作为恢复基线；ON 时默认 resolver 按 glibc 的读法（关键字在行首、只取前 3 个 nameserver）至少要有一个 IPv4 DNS，只有 IPv6 DNS 的 resolver 不受支持；文件中没有可用的 nameserver 时 glibc 查询默认的 `127.0.0.1`，同样被接管。

DNS 映射使用专用 conntrack zone 和标记，避免复用 UDP 源端口时继承其他身份或上一次 ON 的映射。OFF 精确删除本功能的 DNS 映射；仅删除 NAT 规则不足以清除已有映射。不清空全机 conntrack。因此 ON 和 OFF 都依赖 `/usr/sbin/conntrack`：缺少时 ON 在改动网络前拒绝启用，需要清理 DNS 映射的 OFF 也在改动前报错。ON 前还会拒绝这些冲突：其他 nft 表使用 conntrack mark/zone、zone `20262` 中有不属于本功能的连接、端口 `40` 上有不属于核心的监听；每次 ON 都要求 systemd 已加载的 `xq-proxy.service` 带 `CAP_NET_BIND_SERVICE`，并以特权（`+`）执行 `prepare` 和 `attach`、`NeedDaemonReload=no`（后两项 2026-11-28 修订起），从 OFF 开启时还要求 `net.ipv4.ip_unprivileged_port_start` 大于 40（2026-11-14 版本查的是端口 `1053`）。

独立防直连规则只放行必要路径：loopback、IPv4 TUN、专用核心用户到准确 Karing 网关的 TCP4066 和动态 SOCKS UDP 中继、核心以外的 UID 发往私网地址的包，以及没有 socket 的包：核心连接的收尾包（按核心连接标记，只限经 `eth0` 发往 Karing 主机的 tcp/4066、UDP 和相关 ICMP）和发往私网地址的包（收尾 ACK、RST、ICMP 错误，IPv6 的 RS、NS、MLD）。未被接管的非 TUN DNS53 仍在 loopback 放行之前被拒绝；本功能已识别的 DNS 回复单独处理，以兼容客户端源端口为 53 的情况；源端口为 40 而 socket 不属于核心的包在 raw 链被丢弃；进入 `xq-tun` 的 IPv6 单独丢弃；带源路由头的包在私网放行之前被拒绝；核心的 socket 到不了私网。没有对所有旧 `established` 连接无条件放行，也没有给专用代理用户任意公网直连权限。没有 forward 链，转发的流量不过滤（2026-11-27 修订的 forward 链只放行进出 `xq-tun` 的 IPv4）。`output` 链的 20 条规则见“2026-11-28 修订（2026-11-29 部署到本机）”的“策略规则与防直连规则”。

`output` 链末尾 reject 的计数不等于直连尝试。2026-11-14 版本下它在正常运行时约每分钟增长 12 个，主要是核心关闭 Karing 连接后没有 socket 属主的收尾 ACK，见“2026-11-27 只读核对”；2026-11-27 修订按核心连接标记放行这些收尾包之后，末尾 reject 只剩核心启动时 `xq-tun` 的路由器请求（RS）和冷启动之后 `eth0` 的 RS，见“2026-11-28 部署与验收”和“2026-11-28 下午：冷启动观察与 Gemini 审查”。2026-11-28 修订把前者单独计在第 5 条（丢弃），后者和其他没有 socket、发往私网的包由第 18、19 条放行，末尾 reject 只计真正的异常。2026-11-29 本机实测：第一次 ON 约 1.5 分钟后，以及虚拟机冷启动之后的 ON 到 00:47:49，末尾 reject 都是 0；第 5 条各计 1 个 48 字节的 RS，冷启动之后 `eth0` 的 1 个 RS（56 字节）计入第 19 条，见“2026-11-29 部署与验收”。

## 故障与重启行为

- 核心失败时，独立 guard 和表 `20260` 的黑洞路由保留，发往公网的流量不能自动回落到物理接口直连（私网地址本来就直连，不受影响）；被接管的 DNS 查询直接失败，不会改用 WSL 原 DNS。
- 核心每次启动前，`ExecStartPre=+`（`prepare`）以 root 写核心启动记录 `/run/xq-proxyctl/core.json`：绑定 systemd 给这次启动的 `INVOCATION_ID`，记下配置和二进制的摘要，`loaded` 为 false（2026-11-28 修订新增）。核心启动后，`ExecStartPost`（`attach`）先确认端口 `40` 没有被核心以外的进程占用，再核对这份记录和摘要，然后在记录的完整防直连规则仍在时等 `xq-tun` 恰好只有 `172.30.255.1/30` 且已启用（最多约 5 秒；第一次查到设备就关闭它的 IPv6），附加策略路由，最后等待核心在 `127.0.0.1:40` 上的 TCP/UDP 监听就绪（约 3 秒内），把记录的 `loaded` 改为 true；不写 `state.json`，不改写 resolver。任一步不满足时这次启动失败，guard 和黑洞保留。这两步都没有与主控制锁形成互锁。ON 只在 `attach` 确认了 systemd 现在运行的这次启动之后才算完成：一次失败的 ON 之后由 systemd 自动重启的核心不再完成那次 ON，`status` 显示 `上一次 xq_proxyon 没有完成；…`，直到再次执行 `xq_proxyon`（2026-11-27 修订的 `attach` 会把那次 ON 记为完成；这条路径只由测试覆盖）。2026-11-29 本机核对：核心的 `InvocationID` 等于记录中的值，`loaded` 为 true。2026-11-14 版本等待的是入口 `1053`。
- 已经是 ON 时再次执行 ON，先核对 conntrack 与 DNS 资源和核心单元（`CAP_NET_BIND_SERVICE`，2026-11-28 修订起还有以特权执行的 `prepare`、`attach`），再重新装回 guard；核心健康、配置和二进制未变时保持同一核心进程，防直连规则、策略路由和黑洞的问题都就地修好，不重启核心；核心未运行、端点或代理用户变化、TUN 不符、入口监听不完整、配置或二进制变化（2026-11-28 修订按核心启动记录判断）时才重启（先 `systemctl reset-failed`）。2026-11-28 03:17:29 本机核对：重复 ON 前后 MainPID 都是 175363，`NRestarts=0`，journal 没有 `attach completed`；2026-11-29（2026-11-28 修订）重复 ON 前后 MainPID 都是 432854。在 ON 状态下从旧控制器升级后的第一次 ON，会因入口从 `1053` 迁到 `40`（或没有运行版本记录，2026-11-28 修订起是核心启动记录）重启一次核心，从 2026-11-27 修订升级时还把旧形式的 18402 换成新规则（先加新规则、再删旧规则）；本机 2026-11-28 和 2026-11-29 都从干净的 OFF 升级，没有走这条路径。
- OFF 先拒绝新的 DNS 查询、停止新增 DNS 映射并保留 guard，在停止核心前删除 ON 标记，再停止核心、精确清理本功能 DNS 映射、只删除本功能自己的策略规则和路由（含黑洞，删完重新列出核对）并恢复必要的旧版 resolver 残留，然后移除 guard，最后删除 DNS zone 中本功能留下的其他条目。OFF 不停止 `xq-proxy-boot.service`（2026-11-14 版本的 OFF 会停止它）。OFF 中途失败时，`xq_proxystatus` 显示 `OFF，但存在残留配置`，排除原因后再次执行 `xq_proxyoff` 会继续清理。2026-11-28 03:17:40 本机第一次运行新 OFF，之后 `xq_proxystatus` 退出 0、没有残留；03:20:03 的 OFF 之后 `xq-proxy-boot.service` 仍为 `active`。2026-11-29 本机第一次运行 2026-11-28 修订的 OFF（新函数返回 0），之后 `xq_proxystatus` 为 OFF、没有残留。
- 只有 resolver 仍是旧版残留时，ON 和 OFF 才在改动网络前核实原 resolver 恢复基线；基线无效时只接受经过检查的 WSL 原始 `/mnt/wsl/resolv.conf`，两者都无法核实则报错并保留保护规则。resolver 不是旧版残留时，失效的旧基线不影响 ON、重复 ON、OFF 和 `boot-off`（依据代码和离线测试；本机 resolver 是 WSL 链接，不会走到这条路径）。2026-11-14 版本对每一次需要清理的 OFF 和每一次重复 ON 都这样核实，2026-11-15 复核确认这会让失效的旧基线阻塞 OFF 和重复 ON。
- 从干净的 OFF 执行 ON 时先预检、后改动：只读检查、resolver 预检、Karing 握手和 `sing-box check` 全部通过才写 ON 标记、装防直连规则；任一项失败时报错以 `；未改变网络` 结尾，网络不变。2026-11-28 本机从干净的 OFF 开启了 4 次，2026-11-29（2026-11-28 修订）3 次，预检都通过；失败路径只由离线和隔离测试覆盖。2026-11-14 版本先写 ON 标记并装防直连规则，再做 Karing 握手，握手失败会留下防直连规则而核心没有启动，整个发行版断网，直到执行 `xq_proxyoff`（2026-11-15 复核确认；这是把 ON 请求立即当作防直连意图的结果，不是漏保护）。
- ON 标记写在磁盘上，用于保存当前状态和恢复信息，不表示下次开机自动 ON。启动复位服务在相关用户会话之前执行一次 `boot-off`：只在 systemd 仍在启动（`SystemState` 为 `initializing` 或 `starting`）时复位，清除旧 ON 标记，清理可能残留的本功能 DNS 映射、路由（含黑洞）和 guard，恢复普通网络；读不到 `SystemState` 时照常复位；系统已运行时再次启动这个单元会被拒绝（WARNING `boot-off refused: …`，单元失败，提示用 `xq_proxyoff`），所以不能用重启它代替 OFF。此动作不会等待 Karing 上游可用。若上次在 ON 状态下终止发行版，`boot-off` 同样需要 conntrack。2026-11-28 本机从 ON 状态重启发行版（WSL 虚拟机没有重启；按 `boot_id` 不变、`dummy0` 仍在推断，内核里仍有 ON 时的规则和路由），03:18:47 的 `boot-off` 记录 `boot-off completed: owned DNS mappings, routes and guard removed; controller 13d565953691`，单元 `active (exited)`，重新进入后为干净的 OFF；系统已运行时的拒绝只由离线测试覆盖。2026-11-28 修订下，2026-11-29 00:44 虚拟机冷启动时 ON 标记仍在，00:44:37 的 `boot-off` 记录 `boot-off completed: owned DNS mappings, routes and guard removed; controller a744affb0ad6`，重新进入后为 OFF，见“2026-11-29 部署与验收”。本页归档的 unit 与现场相同（`5c71563b…`）。
- 同一个 WSL 运行环境中关闭窗口再新开终端，不一定是完整重启，因此不会自动重置已经手动开启的代理。
- `xq-proxy.service` 本身仍未单独设置开机启动；没有 health service、health timer 或 5 秒重试。
- 状态输出区分配置完整性与有时间限制的默认 DNS 探测。核心运行不等于 DNS 或上游正常；resolver 是 WSL 链接也不再单独构成异常。
- DNS 入口是特权端口 `127.0.0.1:40`：普通用户不能绑定；入口回包只认核心的 socket，源端口 40 而 socket 不属于核心的包在 raw 链丢弃；ON 和 `status` 都核对入口只由核心 MainPID 持有。root 或带 `CAP_NET_BIND_SERVICE` 的进程仍可在核心停止或重启的间隙监听，收到这段时间的查询（它的回答会被丢弃），见脚本说明的“已知限制”。2026-11-28 核对：本机 `ip_unprivileged_port_start` 为 1024，`127.0.0.1:40` 的 TCP/UDP socket 都由核心 MainPID 持有、UID 999，`1053` 无监听；那条 drop 规则计数为 0，它的拦截效果只由隔离命名空间测试证明。2026-11-14 版本的入口 `1053` 是非特权端口，占用者只在 ON 时核对，核心停止或重启的间隙同机任何程序都能监听它并收到被接管的应用 DNS。
- 2026-11-13 只通过实际启动复位单元验证了旧控制器的 `boot-off` 动作，以及新终端不改变 ON/OFF；2026-11-14 修复后也没有新建 WSL 会话或重启发行版（当天 17:46 的完整启动早于修复，运行的是旧控制器的 `boot-off`）。此后 2026-11-14 控制器经历了三次完整发行版启动（2026-11-15 06:21:27、2026-11-27 16:10:19 和 19:58:40），之前都是 ON 状态下正常关机；每次 `boot-off` 都在用户会话之前完成并恢复为 OFF，之后由用户手动 ON，结果为 `on completed: configuration and default DNS healthy`。这是运行日志证据：完整启动后复位为 OFF、随后手动 ON 正常，已观察三次。指南第 9 节要求的 OFF 时联网检查和第二终端检查没有记录，那一版**没有完成重启验收**，详见“2026-11-27 只读核对”。2026-11-27 修订于 2026-11-28 03:18 从 ON 状态重启发行版（`wsl --terminate Ubuntu`；WSL 虚拟机没有重启）：03:18:47 的 `boot-off` 复位为 OFF，重新进入后为干净的 OFF（ON 时留在内核里的规则和路由由它清除，这一点是推断，见“2026-11-28 部署与验收”）；指南第 9 节的 OFF 联网检查通过，第二终端检查由 Claude Code 在新的交互式 Bash 中复现，见“2026-11-28 部署与验收”。新控制器下的虚拟机冷启动在当时还没有发生过；2026-11-28 16:26:32 和 16:27:09 发生了两次，两次 `boot-off` 都正常完成，第一次是 ON 标记仍在、内核里没有残留的情形，见“2026-11-28 下午：冷启动观察与 Gemini 审查”。2026-11-28 修订下，2026-11-29 00:44 ON 标记仍在时的虚拟机冷启动同样由 `boot-off` 复位为 OFF，之后手动 ON 正常；这次冷启动之后的 OFF 联网检查和第二终端检查没有做，见“2026-11-29 部署与验收”。

### nftables 规则集被整体清空

防直连和 DNS 接管都在 `inet xq_proxy` 表中，2026-11-14 版本、2026-11-27 修订和现在运行的 2026-11-28 修订在这一点上相同；下面先写现在运行的修订的后果，2026-11-27 修订和 2026-11-14 版本（2026-11-15 修订相同）的不同之处见本节末尾。控制器只管理这张表，下列操作会连同它一起删除：

- `nft flush ruleset`。
- `nftables.service`：`ExecStop` 是 `nft flush ruleset`，单元已启动时停止它（包括 `restart` 的停止阶段）就会清空，与配置文件内容无关；`ExecStart`、`ExecReload` 是 `nft -f /etc/nftables.conf`，是否清空取决于该文件是否含 `flush ruleset`。本机该文件是 Ubuntu 默认内容，含这一行，所以本机 `start`、`reload`、`restart` 也会清空。2026-11-15 只读核对：本机该单元为 `disabled`、`inactive`，不会在启动时自动运行；2026-11-27 复核相同。

ON 期间本表被清空后（现在运行的 2026-11-28 修订）：

- 改写到 `127.0.0.1:40` 的 DNS 接管立即消失。本机 resolver `10.255.255.254` 是 `lo` 上的本地地址，查询命中 local 路由表、不经过表 `20260` 和 TUN，直接回到 Windows DNS 路径。发往其他地址（局域网和公网 resolver）的 53 端口 IPv4 由策略规则 18388/18389 留在 TUN（由核心经代理回答）或黑洞（TUN 不在时报 `EINVAL`），不会直连；IPv6 DNS 不可达。
- 发往公网、未绑定设备的 IPv4 在核心存活期间仍按策略路由进入 TUN；私网地址照常直连，与 ON 时相同。核心 UID 的 socket 经 18401 查主路由表，没有防直连规则时可以到达任何地址（2026-11-27 修订也是如此）。显式绑定物理网卡的程序（`SO_BINDTODEVICE`、`IP_UNICAST_IF`）不再被拦截：查表 `20260` 失败后内核按 on-link 直接从物理网卡发出（不经网关），可以直达 Windows 宿主等同一网段的主机，53 端口的查询也一样。
- 核心随后停止时，TUN 和表 `20260` 的 TUN 默认路由一起消失，发往公网、未绑定设备的 IPv4 停在常驻的黑洞路由（它不在 nft 表里，不随规则集清空），不经主路由表直连；发往公网的 IPv6 仍被不可达路由阻断。核心异常退出后由 systemd 重启时，`attach` 因找不到本表而拒绝附加路由，黑洞继续生效。

`xq_proxystatus` 此时返回 1，报告 `防直连：缺失`、`DNS 接管：无（防直连规则表缺失，DNS 可能正在直连）` 和 `检查异常：防直连规则表缺失`；没有定时检查，清空后到下一次执行状态命令之间没有提示。执行 `xq_proxyon` 时按修复式开启处理：第一处改动就是装回并记录只阻断形态的规则（新 DNS 被拒绝，不是直连），再做可能拒绝的检查，通过后装回完整规则；也可以执行 `xq_proxyoff` 回到普通网络。以上依据隔离命名空间中的真实内核测试和离线测试（检查通过之后的完整修复只由离线测试覆盖；2026-11-28 修订的 DNS 部分由 `lan_direct`、`ipv6_lan` 组在删除整张表之后验证，见[脚本说明](../WSL_TUN/scripts/xq-proxy/README.md)），没有在本机宿主上清空过规则集。

2026-11-27 修订（本机 2026-11-28 02:18 到 2026-11-29 00:33 运行）没有私网规则和 DNS 规则：同样情况下，私网地址和发往其他 resolver 的 IPv4 DNS 也按 18402 进入 TUN 或黑洞（IPv6 进入表 `20260` 的不可达路由），`10.255.255.254` 和绑定物理网卡的程序同上。

2026-11-14 版本（2026-11-15 修订相同）没有常驻黑洞：同样情况下，绑定物理网卡的程序在核心存活期间就可以直连，核心停止后 TUN 和表 `20260` 的 IPv4 默认路由一起消失，IPv4 流量直连出站；`attach` 同样因找不到本表而报错；`xq_proxyon` 通过只读检查后才装回防直连规则，再做握手等步骤。这些现象于 2026-11-15 在无特权的一次性网络命名空间中用真实内核确认（用的是 2026-11-15 修订的控制器；systemd、核心和 Karing 为替身，自动重启一项只确认了 `attach` 拒绝附加路由），没有在本机宿主上清空过规则集。

记录这些是为了说明保证到哪里为止，不代表清空规则集是安全操作：ON 期间不要执行这些操作。

## 2026-12-11 原机器升级到修订 F 与验收

**状态：2026-12-11 07:16（America/Los_Angeles）由用户在原机器用 `upgrade.py --install` 从 2026-11-28 修订直接升级到修订 F（替换控制器、`xq-proxy.service` 和 `proxy.bash`，执行 `daemon-reload`，启动复位单元不变，备份 `/var/backups/xq-proxy-before-upgrade-20261211T151600Z-aa47182a`）。OFF 13 条 PASS、`check` 为 3；ON 22 条 PASS、`check` 为 0；ON 状态下 `wsl --shutdown` 冷启动后，修订 F 的 `boot-off`（`controller 2286fa54b7c1`）完成，重新进入后为 OFF；再 ON 22 条 PASS，`check` 为 0、`status --upstream` 为 0，保持健康 ON。重复 ON 和修订 F 的 OFF 没有在原机器上执行。**

原机器是本页 2026-11-13 至 2026-11-29 各节所说的“本机”（时间为 America/Los_Angeles），不是修订 A 至 F 各节“本机实录”中的 `workpcchris`。它 2026-11-29 00:33 起运行 2026-11-28 修订，中间的修订 A 至 E 都没有在它上面部署过。从 2026-11-28 修订直接升级到修订 F 此前只由 `upgrade.py` 的演练（临时根目录）覆盖，这是第一次在真机上执行。

| 受管文件 | 2026-11-28 修订（升级前） | 2026-12-10 修订 F（升级后） |
| --- | --- | --- |
| `xq-proxyctl` → `/usr/local/sbin/xq-proxyctl` | `a744affb0ad67a346c80622f0a85a247aa9a4a2e4d9ee7ea0a7a86321781ab78` | `2286fa54b7c1151040aa4abb5abd48150db2792ab3b18e9fc9b179a4d71fa66d` |
| `xq-proxy.service` | `0014f835a33806e2086581796cff53fc835c17add212ed8b4505cfdc7c3f29c6` | `db2771ef112ad6a1b4f54ca3ef74dc13cc2bd0fdf14edba84823f9592ff19bab` |
| `xq-proxy-boot.service` | `5c71563b0b722546bc3995f06f345c02d6d311565233ed39368d97e1be3560e4` | 不变 |
| `proxy.bash` → `~/.config/xq/proxy.bash` | `b581cc3edfdeb8c2ddc31e427929aab6f0375aef9f37061b99e5baba423a2d9c` | `1a42807ada7fdd57cc6417cec032ef1c4a746ada072efbb6d3e1203b263558c0` |

这次升级一并带来修订 A 至 F 的改动（见下文各修订的小节和[脚本说明](../WSL_TUN/scripts/xq-proxy/README.md)）。在原机器上看得见的几项：核心配置拒绝公网 ICMP（修订 A）；干净 ON 前经 Karing 的 DoH 预检（修订 A，修订 D 起发 `POST`）；`xq-proxy.service` 由 `Restart=on-failure`、30 秒内最多启动 5 次改为 `Restart=always`、不限次数（修订 A），核心从标准输入读配置，`SIGHUP` 不再让它重建 TUN（修订 D）；普通用户免密码的 `xq_proxystatus --quick` 和 `--fingerprint`（修订 B）；`sudo xq-proxyctl check` 和上游探测（修订 E）。策略规则、路由表和防直连规则的形态不变。

### 升级前只读核对（06:46–06:50，ON，2026-11-28 修订）

由 Claude Code 运行（需要 root 的经 `sudo`），只读，没有开关代理：

- 已安装文件：控制器、`xq-proxy.service` 和 `proxy.bash` 是上表的 2026-11-28 发布版，启动复位单元与修订 F 相同。
- `sudo xq-proxyctl status` 退出 0：已开启，配置检查正常，默认 DNS 探测成功。核心 MainPID `1038`，05:57:45 启动，`NRestarts=0`；`InvocationID` 等于核心启动记录中的 `invocation`，`loaded` 为 `true`。已加载的单元为 `Restart=on-failure`、`RestartUSec=2s`、`StartLimitIntervalUSec=30s`、`StartLimitBurst=5`、`StandardInput=null`，`ExecStart=/usr/bin/sing-box run -c /etc/xq-proxy/sing-box.json`。
- 2026-11-29 验收之后的 journal（`journalctl -t xq-proxyctl`）没有失败、拒绝或中断的记录，只有：2026-12-01 16:09:02 的 `boot-off`（那次启动只运行到 16:09:45，没有 ON）；2026-12-11 05:46:05 虚拟机冷启动后的 `boot-off`，05:46:25–26 ON，05:47:30 核心随发行版停止，05:47:35 又一条 `boot-off completed: …; controller a744affb0ad6`（PID 96），05:57:45–48 再 ON。05:46 和 05:57 两次核心启动在同一次内核启动内（`journalctl --list-boots` 中是同一项），所以 05:47 是发行版在 ON 状态下重启而虚拟机没有重启，2026-11-28 修订的 `boot-off` 把它复位为 OFF。这是按 journal 推断的：当时没有列出内核状态，重启的原因也没有记录。
- 核心日志（这次启动）有 38 条 ERROR，都是连接关闭时的 `connection download closed: … endpoint not connected`。
- 防直连计数（05:57:45 的 ON 起）：最后一条 reject、第 14 条（核心）和第 2 条（不经 TUN 的 53 端口）都是 0；第 13 条 2 个包、89 字节，正是下面 `host-accept.py` 的两个绑定 `eth0` 的探测（60 字节的 SYN 和 29 字节的 UDP）；第 11 条 1 个 84 字节的包是它对网关的 `ping`；第 5 条 1 个 48 字节的包。
- 修订 F 的 `python3 -I -B tests/host-accept.py --expect on`（普通用户）：18 条 PASS、4 条 FAIL、0 条 UNVERIFIED，退出码 1。三条 FAIL 是部署指纹（已安装的是 2026-11-28 修订，预期如此）。第四条是 `公网 ICMP ping 203.0.113.1（TEST-NET-3）— 收到 2 个回应`：2026-11-28 修订的核心配置没有 ICMP 的 reject 规则（`/etc/xq-proxy/sing-box.json` 中没有 `"icmp"`），gVisor 栈自己回 echo reply，ON 时 `ping` 任何公网地址都显示有回应；包没有离开本机，不是泄漏。修订 A 为此在核心配置中加了 ICMP 的 reject 规则；这个现象此前没有在原机器上测过。其余各项（内核选路、IPv6 阻断、DNS 接管、绑定 `eth0` 的 TCP 和 UDP 被本机拒绝、私网直连、HTTPS、STUN 映射与 HTTPS 出口相同、启动复位单元）都 PASS。
- `sudo python3 -I upgrade.py --check`：计划与下面第 3 步相同，因端口 40 由本功能的核心监听、不是干净的 OFF（10 项）而拒绝，返回 1，没有改动。

### 升级与验收（07:15–07:19，用户在自己的终端执行）

改动原机器的命令都由用户在自己的终端执行；时间取自 journal 和备份目录名。

1. `sha256sum -c SHA256SUMS`（在 `WIKI/WSL_TUN` 中）：27 项全部 OK。
2. 07:15:43 2026-11-28 修订的 OFF（旧函数 `xq_proxyoff`）：`off completed: owned DNS mappings, routes and guard removed; controller a744affb0ad6`，`直连出口 IP：<直连出口 IP>`；随后 `xq_proxystatus` 为已关闭，没有“检查异常”行。
3. `sudo python3 -I upgrade.py --check` 返回 0（`检查通过，未改动任何东西。`）：替换控制器 `a744affb0ad6…` → `2286fa54b7c1…`、`xq-proxy.service` `0014f835a338…` → `db2771ef112a…` 和 `proxy.bash` `b581cc3edfde…` → `1a42807ada7f…`，启动复位单元不变，需要 `daemon-reload`，`state.json` 只备份，干净的 OFF。
4. 07:16:00 `sudo python3 -I upgrade.py --install` 返回 0：备份 `/var/backups/xq-proxy-before-upgrade-20261211T151600Z-aa47182a`，替换上述三个文件，执行 `daemon-reload`；四个文件的 sha256、权限和属主，`systemd` 已加载新单元、启动复位仍启用、核心单元不自启，已加载的 `xq-proxy.service` 给核心的能力与以 root 执行的 `prepare`、`attach`，新版控制器的 `status`（返回 0）和干净的 OFF 都核对通过，输出 `升级完成：代理保持 OFF，网络和服务没有改动。`，随后打印 7 步验收步骤（第 1 步是 `source ~/.bashrc`）。
5. `source ~/.bashrc` 之后，OFF 状态下：`python3 -I -B tests/host-accept.py --expect off` 13 条 PASS、0 FAIL、0 UNVERIFIED（没有 `xq-tun`、本功能的规则和表 `20260` 的路由，UID 65534 到 `1.1.1.1` 经 `eth0` 主表，`example.com` 解析正常，直连 HTTPS 返回 `<直连出口 IP>`，四个部署指纹与修订 F 相同）；`sudo xq-proxyctl check` 为 `检查结果：3（代理为 OFF：不经代理，按设计直连）`，退出码 3。
6. 07:16:23–24 修订 F 第一次 ON 返回 0（干净 ON，先经 Karing 做 DoH 预检）：配置检查正常，默认 DNS 成功（`10.255.255.254`，`example.com A`），`公网出口 IP：<代理出口 IP>`；journal `attach completed: TUN routes and local DNS TCP/UDP 40 ready; resolver unchanged` 与 `on completed: configuration and default DNS healthy; controller 2286fa54b7c1`。随后 `xq_proxystatus` 健康；`host-accept.py --expect on` 22 条 PASS、0 FAIL、0 UNVERIFIED，其中公网 ICMP 一项为 `没有回应（2 packets transmitted, 0 received, +2 errors, 100% packet loss, time 999ms）`，升级前的假回应消失；`sudo xq-proxyctl check` 为 `检查结果：0（已开启，配置完整，默认 DNS 正常）`，退出码 0。
7. ON 状态下在 Windows 执行 `wsl --shutdown`，虚拟机冷启动：上一次启动的 journal 止于 07:17:30，重启前最后一个事件是 07:16:24 的 `on completed`；`uptime -s` 为 07:17:32，新的 `boot_id` 为 `9d62c032-…`。07:17:35 修订 F 的 `boot-off` 记 `boot-off completed: owned DNS mappings, routes and guard removed (0 rules, 0 routes, guard table absent, core not running); controller 2286fa54b7c1`（冷启动的内核本来是空的，计数为 0）。重新进入后，`sudo journalctl -t xq-proxyctl -b` 中的 `boot-off completed` 只有这一条，`xq_proxystatus` 为已关闭。
8. 07:18:18–19 `xq_proxyon` 返回 0（配置检查正常、默认 DNS 成功、`公网出口 IP：<代理出口 IP>`，与重启前相同；journal `attach completed: …` 与 `on completed: … controller 2286fa54b7c1`）；`host-accept.py --expect on` 22 条 PASS、0 FAIL、0 UNVERIFIED。

### 升级后只读核对（07:23 起，ON，修订 F）

由 Claude Code 运行（需要 root 的经 `sudo`），只读：

- 普通用户，不用 `sudo`：`xq-proxyctl status --quick` 返回 0（运行期标记存在、核心 `active`、启动复位已启用、有效选路与运行期标记一致）；`xq-proxyctl fingerprint` 返回 0：控制器 `2286fa54b7c1`、`xq-proxy.service` `db2771ef112a`、`xq-proxy-boot.service` `5c71563b0b72`、核心 `fe23d7000aaa`、核心配置 `f089962ffccb`。
- `sudo xq-proxyctl check` 返回 0（`检查结果：0（已开启，配置完整，默认 DNS 正常）`）；`sudo xq-proxyctl status --upstream` 返回 0（`上游 DoH 探测（以 xq-proxy 身份绕过核心，经 Karing 直接发出）：成功（经 Karing 172.21.32.1:4066，cloudflare-dns.com（1.1.1.1:443）的 TLS 与 DoH 查询正常）（用时 0.8 秒）`）。
- 核心 MainPID `611`，07:18:18 启动，`NRestarts=0`，`NeedDaemonReload=no`；已加载的单元为 `Restart=always`、`StartLimitIntervalUSec=0`、`StandardInput=file`，`ExecStart=/usr/bin/sing-box run -c stdin`；启动复位单元 `enabled`，核心单元 `disabled`。`InvocationID` 等于核心启动记录中的 `invocation`，`loaded` 为 `true`。记录中的配置摘要由升级前的 `0c0b54078ca2…` 变为 `f089962ffccb…`：新控制器生成的核心配置带拒绝 ICMP 的规则（文件中的 `"icmp"` 由 0 处变为 1 处）；核心二进制的摘要 `fe23d7000aaa…` 不变。
- `state.json`：阶段 `active`，`dns_port` 为 40，没有 `running_*` 项。策略规则 IPv4 11 条、IPv6 6 条；表 `20260` 有 `default dev xq-tun`、`blackhole default metric 32760` 和 IPv6 的 `unreachable default`。
- 防直连 `output` 链仍是 20 条，形态与 2026-11-28 修订相同。计数（07:18:18 的 ON 起）：最后一条 reject、第 14 条和第 2 条都是 0；第 13 条 2 个包、89 字节，是第 8 步 `host-accept.py` 的两个探测；第 5 条 1 个 48 字节的包（按大小推断为 `xq-tun` 的 RS，与此前的记录相同）；第 19 条 3 个包、168 字节（每个 56 字节，按大小推断为冷启动之后 `eth0` 的 RS）。
- `sudo python3 -I upgrade.py --list`：升级备份 3 个，都能核验；这次的为 `2026-11-28 → 2026-12-10 修订 F | 文件：xq-proxyctl, xq-proxy.service, proxy.bash | 结果：installed — 升级完成（可作为 --rollback 候选）`，2026-11-28 和 2026-11-29 那两个列为多步升级的较早备份。返回码是 1：`/var/backups` 中 2026-11-13、2026-11-14 手工部署时留下的三个目录（`xq-proxy-before-deploy-yrrosx1p`、`xq-proxy-before-default-off-b7ics53n`、`xq-proxy-before-dns-reliability-muj3aj8z`，见“备份与迁移”）名称既不属于升级备份也不属于首次安装备份，被列为“未知 xq-proxy 条目”、无法核验，`--list` 有无法核验的条目时返回 1。这次的 `--check` 和 `--install` 不受它们影响。

### 没有做或没有观察到的

- `upgrade.py` 打印的第 4 步（记下核心 PID 后重复 `xq_proxyon`，PID 应不变）和第 7 步（`xq_proxyoff` 后没有残留）没有做：修订 F 在原机器上没有执行过重复 ON，也没有拆过运行中的 ON（升级前的 OFF 是 2026-11-28 修订执行的）。这两项 2026-12-10 在 `workpcchris` 上做过，见下一节。
- 重启是虚拟机冷启动，修订 F 的 `boot-off` 面对的是空的内核（计数为 0）；发行版重启而内核不变、由 `boot-off` 删掉 ON 留下的规则这一种，修订 F 在原机器上没有观察到（`workpcchris` 上观察到了）。复位的证据是重启前最后一个事件为 `on completed`、重启后为 OFF。
- 重启之后、再次 ON 之前只运行了 `xq_proxystatus`，没有做指南第 9 节的 OFF 联网检查和第二终端检查；重启之后的 ON 没有再运行 `xq_proxystatus`（07:23 的 `check` 运行了完整的 `status`，返回 0）。重启前没有记 `boot_id`（上面的取自 `journalctl --list-boots`）。
- OFF 状态下没有运行 `status --upstream`；没有核对 `SIGHUP`（修订 D）；没有重做 2026-11-29 的 Windows 经 WSL IP 访问 WSL 内服务的检查（私网直连只有 `host-accept.py` 对网关的 `ping`）；没有做 `--rollback` 回滚演练。
- 只由测试覆盖、没有在宿主上演练的与 `workpcchris` 相同：`check` 的 1、2、4，默认 DNS 探测失败时的上游判断，以及修订 F 有意改变的几种不受支持的手工状态。

### 备份与回滚

`/var/backups/xq-proxy-before-upgrade-20261211T151600Z-aa47182a/` 中是 2026-11-28 修订的 `xq-proxyctl`、`xq-proxy.service`、`proxy.bash` 和当时的 `state.json`（只备份，不恢复）。回到 2026-11-28 修订：先 `xq_proxyoff`，再执行 `sudo python3 -I <仓库>/WIKI/WSL_TUN/scripts/xq-proxy/upgrade.py --rollback /var/backups/xq-proxy-before-upgrade-20261211T151600Z-aa47182a`，然后 `source ~/.bashrc` 或新开终端；没有执行过。更早的两个升级备份要在这一个回滚之后才能用（从新到旧）。

## 2026-12-10 修订（修订 F）与验收

**状态：2026-12-10 15:47（+08:00）由用户在 `workpcchris` 用 `upgrade.py --install` 从修订 D 直接升级到修订 F（只替换控制器，不需要 `daemon-reload`，备份 `/var/backups/xq-proxy-before-upgrade-20261210T074753Z-3eb17690`；同日的修订 E 没有单独部署，它的改动都在修订 F 中）。OFF 时 `check` 为 3；ON 时 `check` 为 0、`status --upstream` 为 0、ON 22 条 PASS，重复 ON 时核心 MainPID 不变；ON 状态下重启发行版（内核不变）后，修订 F 的 `boot-off` 删掉 ON 留下的规则、路由和防直连表，复位为 OFF（`controller 2286fa54b7c1`），随后虚拟机冷启动，`boot-off` 同样由修订 F 完成；重启后再 ON，`check` 为 0、22 条 PASS；16:50 修订 F 的 OFF 拆掉运行中的 ON（17 条规则、2 条路由、防直连表，停止核心），OFF 13 条 PASS，再 ON 22 条 PASS，保持健康 ON。**

| 受管文件 | 2026-12-09 修订 D | 2026-12-10 修订 F |
| --- | --- | --- |
| `xq-proxyctl` → `/usr/local/sbin/xq-proxyctl` | `51cacb56db500d114e9b97d72b052b5972b6aab75be17d5c1d58de864e0d5712` | `2286fa54b7c1151040aa4abb5abd48150db2792ab3b18e9fc9b179a4d71fa66d` |
| `xq-proxy.service` | `db2771ef112ad6a1b4f54ca3ef74dc13cc2bd0fdf14edba84823f9592ff19bab` | 不变 |
| `xq-proxy-boot.service` | `5c71563b0b722546bc3995f06f345c02d6d311565233ed39368d97e1be3560e4` | 不变 |
| `proxy.bash` → `~/.config/xq/proxy.bash` | `1a42807ada7fdd57cc6417cec032ef1c4a746ada072efbb6d3e1203b263558c0` | 不变 |

主要变更（细节见脚本说明的[“2026-12-10 修订 F”](../WSL_TUN/scripts/xq-proxy/README.md#2026-12-10-修订-f)和[“2026-12-10 修订 E”](../WSL_TUN/scripts/xq-proxy/README.md#2026-12-10-修订-e)，来由见 [TUN 方案对比](../TUN方案对比.md) WSL 清单第 5、18 条、第 20 条的一处后续修正和“可选”中的一项）：
1. **`sudo xq-proxyctl check`**（修订 E，第 5 条）：退出码 0 为 ON 且健康，1 为有问题但防直连规则已核实、不会直连，2 为无法确认没有直连，3 为 OFF，4 为控制锁被占用而跳过。
2. **上游探测**（修订 E，第 18 条）：默认 DNS 探测失败时，以核心账号绕过核心、经 Karing 发同一个 DoH 查询并复测，分清故障在 Karing 或节点还是在核心；`sudo xq-proxyctl status --upstream` 单独探测。
3. OFF 状态只在核心确定已停止时报告同名 `xq-tun`（修订 E，第 20 条后续）。
4. **删掉 2026-11-28 之前的迁移代码**（修订 F）：旧版 TUN resolver 的恢复、DNS 入口 1053 → 40 的迁移、旧形态 `18402` 的替换。按指南安装或升级的机器上行为不变，只在不受支持的手工状态下不同，例如旧形态的 `18402` 算别人的规则，要先 OFF 再手工删除（见脚本说明的[“路由”](../WSL_TUN/scripts/xq-proxy/README.md#路由)）。

验证范围（2026-12-10，由 Claude Code 运行；root 的命名空间测试经 `sudo` 在新建的网络命名空间中运行，没有改动宿主网络）：离线控制器 203 项、升级工具 102 项、安装器 28 项、`proxy.bash` 8 项、`host-accept.py` 61 项全部 OK，`netns-check.py` root 47 条 PASS、rootless 39 条 PASS 和 1 条 SKIPPED（修订 E 时为控制器 215 项、root 48 条、rootless 40 条）。“行为不变”的差分、中断扫描、回滚、升级演练和变异测试见脚本说明。

### 部署步骤（2026-12-10 实际执行的）

整套步骤在用户自己的终端执行，不要在依赖本机网络的会话里执行；OFF 期间经代理的连接会断开。

```bash
cd <仓库>/WIKI/WSL_TUN/scripts/xq-proxy
xq_proxyoff && xq_proxystatus                   # 应为已关闭，没有“检查异常”行
sudo python3 -I upgrade.py --check && sudo python3 -I upgrade.py --install   # 只替换控制器 51cacb56… → 2286fa54…，不需要 daemon-reload
sudo xq-proxyctl check; echo "exit $?"          # 应为 3
xq_proxyon && xq_proxystatus
```

之后照 `upgrade.py` 打印的验收步骤做 ON 状态下的重启，应记 `boot-off completed: … controller 2286fa54b7c1`。建议的完整顺序（另有 `sha256sum -c SHA256SUMS`、`host-accept.py --expect off` 和 `--expect on`、OFF 与 ON 时的 `status --upstream`）见脚本说明“2026-12-10 修订 E”的部署步骤。回滚：OFF 之后 `sudo python3 -I upgrade.py --rollback /var/backups/xq-proxy-before-upgrade-20261210T074753Z-3eb17690`。

本机实录（2026-12-10，+08:00；改动本机的命令由用户在自己的终端执行，Claude Code 只运行只读核对和一次不关闭代理的重复 ON）：
1. 升级前（ON）：Claude Code 在 `WIKI/WSL_TUN` 中执行 `sha256sum -c SHA256SUMS`，全部 OK；已安装的控制器为修订 D（`51cacb56db50…`）；`upgrade.py --check` 列出与第 3 步相同的计划，因端口 40 由本功能的核心监听、不是干净的 OFF（10 项）而拒绝，返回 1，没有改动。
2. 15:47:47 修订 D 的 OFF：`off completed: owned DNS mappings, routes and guard removed (17 rules, 2 routes, guard table deleted, core stopped); controller 51cacb56db50`，`直连出口 IP：<直连出口 IP>`；随后 `xq_proxystatus` 为已关闭，没有“检查异常”行。
3. `--check` 返回 0：只替换控制器 `51cacb56db50…` → `2286fa54b7c1…`，两个单元和 `proxy.bash` 不变，不需要 `daemon-reload`，干净的 OFF。
4. 15:47:53 `--install` 返回 0：备份 `/var/backups/xq-proxy-before-upgrade-20261210T074753Z-3eb17690`，只替换控制器；四个文件的 sha256、权限和属主，`systemd` 加载的 `xq-proxy.service` 给核心的能力与以 root 执行的 `prepare`、`attach`，新版控制器的 `status`（返回 0）和干净 OFF 都核对通过；journal `upgrade installed: xq-proxyctl 2286fa54b7c1…; backup /var/backups/xq-proxy-before-upgrade-20261210T074753Z-3eb17690`。
5. `sudo xq-proxyctl check`：`检查结果：3（代理为 OFF：不经代理，按设计直连）`，退出码 3。
6. 15:48:07 第一次 ON 返回 0（干净 ON，先经 Karing 做 DoH 预检）：配置检查正常，默认 DNS 成功（`10.255.255.254`，`example.com A`），`公网出口 IP：<代理出口 IP>`；journal `attach completed: TUN routes and local DNS TCP/UDP 40 ready; resolver unchanged` 与 `on completed: configuration and default DNS healthy; controller 2286fa54b7c1`。随后 `xq_proxystatus` 健康。
7. Claude Code 只读核对（ON）：已安装控制器的 sha256 为 `2286fa54b7c1…`；`check` 返回 0（`检查结果：0（已开启，配置完整，默认 DNS 正常）`）；`status --upstream` 返回 0（`上游 DoH 探测（以 xq-proxy 身份绕过核心，经 Karing 直接发出）：成功（经 Karing <Windows 网关>:4066，cloudflare-dns.com（1.1.1.1:443）的 TLS 与 DoH 查询正常）（用时 0.8 秒）`）；`host-accept.py --expect on` 22 条 PASS、0 FAIL、0 UNVERIFIED（部署指纹 `2286fa54b7c1`、`db2771ef112a`、`5c71563b0b72`、`1a42807ada7f`）；`ip -4 rule show pref 18402`、`ip -6 rule show pref 18402` 都只有本功能的 `from all iif lo lookup 20260`。
8. 15:48:56 Claude Code 经 `sudo` 再执行一次 ON：返回 0，核心 MainPID `512698` 前后相同（重复 ON 不重启健康的核心），journal 再记一条 `on completed: … controller 2286fa54b7c1`。
9. ON 状态下重启（Windows 侧执行的命令没有记录，以下按 journal 与 `journalctl --list-boots`）：
   - 15:52:50 发行版关机流程停止核心；15:52:53 发行版重新启动，内核没有重启（`boot_id` 仍为 2026-12-09 19:09 冷启动的 `892665c4-…`），修订 F 的 `boot-off` 记 `boot-off completed: owned DNS mappings, routes and guard removed (17 rules, 2 routes, guard table deleted, core not running); controller 2286fa54b7c1`：ON 留在内核中的规则、路由和防直连表由修订 F 删除，复位为 OFF。
   - 15:53:06 发行版再次停止，随后虚拟机冷启动（`uptime -s` 为 15:53:12，新 `boot_id` `4be3d003-…`）。这时开关已是 OFF，15:53:17 的 `boot-off` 面对空的内核，记 `(0 rules, 0 routes, guard table absent, core not running); controller 2286fa54b7c1`。
   - 用户重新进入后：`xq_proxystatus` 为已关闭；`sudo journalctl -b -t xq-proxyctl` 中只有 15:53:17 这一条 `boot-off completed`（15:52:53 那条在上一次启动的 journal 中）；`ip rule show pref 18402` 为空。
10. 15:53:44–45 重启后 `xq_proxyon` 返回 0（配置检查正常、默认 DNS 成功、`公网出口 IP：<代理出口 IP>`；journal `on completed: … controller 2286fa54b7c1`）。Claude Code 只读核对：`check` 返回 0；`host-accept.py --expect on` 22 条 PASS、0 FAIL、0 UNVERIFIED；`18402` 上仍只有本功能的规则；核心 MainPID `792`、`NRestarts=0`；`upgrade.py --list` 返回 0，升级备份 6 个，这次的为 `2026-12-09 修订 D → 2026-12-10 修订 F | 文件：xq-proxyctl | 结果：installed — 升级完成（可作为 --rollback 候选）`。
11. 16:50:00 用户执行修订 F 的 OFF，这是修订 F 第一次在本机拆运行中的 ON：`off completed: owned DNS mappings, routes and guard removed (17 rules, 2 routes, guard table deleted, core stopped); controller 2286fa54b7c1`，`直连出口 IP：<直连出口 IP>`；`xq_proxystatus` 为已关闭，没有“检查异常”行。OFF 状态下：`host-accept.py --expect off` 13 条 PASS、0 FAIL、0 UNVERIFIED（没有 `xq-tun`、本功能的规则和表 `20260` 的路由，UID 65534 到 `1.1.1.1` 经 `eth0` 主表，`example.com` 解析和直连 HTTPS 正常，部署指纹为修订 F）；`check` 为 3；`status --upstream` 返回 0（上游 DoH 探测成功，用时 0.8 秒）；`getent ahostsv4 ip.sb` 解析成功，直连的 `curl --disable -4 … https://icanhazip.com` 返回 `<直连出口 IP>`。16:50:25 再 ON 返回 0（配置检查正常、默认 DNS 成功、`公网出口 IP：<代理出口 IP>`；journal `on completed: … controller 2286fa54b7c1`），`xq_proxystatus` 健康。Claude Code 只读核对：`check` 为 0，`host-accept.py --expect on` 22 条 PASS，`18402` 上只有本功能的规则，核心 MainPID `25422`、`NRestarts=0`。

没有做或没有观察到的：升级后、重启前的 OFF 状态只运行了 `check`（`host-accept.py --expect off`、`status --upstream` 和 OFF 联网检查到第 11 步才做）；重启前没有记 `boot_id`（上面两个取自 `journalctl --list-boots`）；重启后首次 ON 前的 OFF 联网检查（`getent`、直连的 `curl`）和第二终端检查没有做（OFF 联网检查在第 11 步的 OFF 中做了）；重启后 ON 没有再运行 `xq_proxystatus`（`check` 运行了完整的 `status`，返回 0）；没有做 `--rollback` 回滚演练。只由测试覆盖、没有在宿主上演练：`check` 的 1、2、4，默认 DNS 探测失败时的上游判断（本机只观察到上游探测成功），以及修订 F 有意改变的几种不受支持的手工状态（本机没有旧形态的 `18402`、旧版 TUN resolver 或缺 `dns_port` 的记录）。

## 2026-12-09 修订（修订 D）与验收

**状态：2026-12-09 19:06（+08:00）由用户在 `workpcchris` 用 `upgrade.py --install` 从修订 C 原地升级（替换控制器与 `xq-proxy.service` 并 `daemon-reload`，备份 `/var/backups/xq-proxy-before-upgrade-20261209T110647Z-41fd7157`），OFF 13 条、ON 22 条 PASS，`systemctl kill -s HUP xq-proxy.service` 后核心记 `reload service: decode config at stdin`、MainPID `94202` 不变，随后 ON 验收 22 条 PASS（TUN 和路由没有被重建）；ON 状态下重启 WSL（虚拟机冷启动）后 `boot-off` 由修订 D 复位为 OFF（`controller 51cacb56db50`），`appendWindowsPath=false` 生效，重启后再 ON 22 条 PASS，保持健康 ON。**

| 受管文件 | 2026-12-09 修订 C | 2026-12-09 修订 D |
| --- | --- | --- |
| `xq-proxyctl` → `/usr/local/sbin/xq-proxyctl` | `072373a8e6c1f20ae80e5548fd6d4fce1e8603924bad48922b442a1075e6cf9a` | `51cacb56db500d114e9b97d72b052b5972b6aab75be17d5c1d58de864e0d5712` |
| `xq-proxy.service` | `a8eeb9fecf9561930aa1fadbad0abfcd9454ffa2dd1a0af7a7ff05684ce586eb` | `db2771ef112ad6a1b4f54ca3ef74dc13cc2bd0fdf14edba84823f9592ff19bab` |
| `xq-proxy-boot.service` | `5c71563b0b722546bc3995f06f345c02d6d311565233ed39368d97e1be3560e4` | 不变 |
| `proxy.bash` → `~/.config/xq/proxy.bash` | `1a42807ada7fdd57cc6417cec032ef1c4a746ada072efbb6d3e1203b263558c0` | 不变 |

主要变更（细节见[脚本说明的“2026-12-09 修订 D”](../WSL_TUN/scripts/xq-proxy/README.md#2026-12-09-修订-d)，来由见 [TUN 方案对比](../TUN方案对比.md) WSL 清单第 11、12、16、17、19–23 条）：
1. **`SIGHUP` 不再让核心重建 TUN**（第 17 条）：`StandardInput=file:/etc/xq-proxy/sing-box.json`、`ExecStart=/usr/bin/sing-box run -c stdin`。重载时核心读不到配置，记 `reload service: decode config at stdin`，原实例和路由不动。
2. **DoH 预检与核心一致**（第 22 条）：`POST /dns-query`、`application/dns-message`。
3. **重复的键**（第 23 条）：核心配置中同一对象里重复的键算偏离，`prepare` 拒绝启动核心。
4. **OFF 状态**（第 20 条三项）：分清“存在残留配置”和“无法核实是否还有残留”；没有核心而已有 `xq-tun` 时报告开启会被拒绝；`--quick` 只把指向 `xq-tun` 或表 `20260` 的选路算作失败。
5. 工具与测试：`upgrade.py --list` 认 `mkdtemp` 名称的首次安装备份，`install.py` 在最后一步之后写完成标记（第 16 条）；`netns-check.py` 按 `(st_dev, st_ino)` 比较命名空间（第 12 条），以应用 UID 核对 LSRR、SSRR（第 19 条，见下），核对被拒绝的绑定网卡 SYN 不留邻居条目（第 20 条）。文档改正“本修订”等过时说法（第 21 条），写明测试要 Python 3.11 以上（第 11 条）。

验证范围（2026-12-09，由 Claude Code 运行；root 的命名空间测试经 `sudo` 在新建的网络命名空间中运行，没有改动宿主网络）：
- 离线：控制器 189 项、升级工具 102 项、安装器 28 项、`proxy.bash` 8 项、`host-accept.py` 61 项，全部 OK。
- 命名空间：`netns-check.py` root 47 条 PASS、rootless 39 条 PASS 和 1 条 SKIPPED。
- 变异：29 处，全部有测试失败（第一轮存活的 1 处补了子测试）。独立代理在 `umask 0000` 沙箱下重跑全部离线套件并逐行复核改动文件与本机环境配置，未发现代码缺陷。
- 本机实验（不是仓库测试）：用临时 systemd 单元核对 `-c stdin` 时 `SIGHUP` 不重载、`-c /dev/stdin` 时照样重载，`StandardInput=file:` 由 systemd 以 root 打开（`User=nobody` 的临时单元读到了 0600 的文件）；新的 DoH 探测经 Karing 对真实上游退出 0；LSRR、SSRR 在本机 6.18 内核上普通用户 `setsockopt` 即得 `EPERM`（没有 nft 规则的新命名空间里也一样），RR、TS 选项可以设置，所以这个 `EPERM` 来自内核的能力检查，不是防直连第 9、10 条（第 19 条的前提在本机不成立）。
- 只由测试覆盖、没有在宿主上演练：核心配置含重复键（第 23 条）、OFF 状态列不出对象报“无法核实” / 外来 `xq-tun` 提示 / `--quick` 第三方路由提示（第 20 条三项），以及 `upgrade.py --list` 的 `mkdtemp`/未完成安装情形与 `install.py` 完成标记（第 16 条）。

### 部署步骤（建议的顺序；2026-12-09 实际执行的见下面的本机实录）

整套步骤在用户自己的终端执行，不要在依赖本机网络的会话里执行；OFF 期间经代理的连接会断开。

```bash
cd <仓库>/WIKI/WSL_TUN && sha256sum -c SHA256SUMS
xq_proxyoff && xq_proxystatus                   # 应为已关闭，没有“检查异常”行
cd scripts/xq-proxy
sudo python3 -I upgrade.py --check             # 计划：替换控制器和 xq-proxy.service，需要 daemon-reload
sudo python3 -I upgrade.py --install
python3 -I -B tests/host-accept.py --expect off
xq_proxyon && xq_proxystatus
python3 -I -B tests/host-accept.py --expect on
systemctl show -p MainPID --value xq-proxy.service
sudo systemctl kill -s HUP xq-proxy.service     # 可选：第 17 条
systemctl show -p MainPID --value xq-proxy.service    # 应与上面相同
sudo journalctl -u xq-proxy.service -n 20 --no-pager  # 应有 reload service: decode config at stdin
xq_proxystatus                                  # 仍应返回 0
```

之后照 `upgrade.py` 打印的验收步骤做 ON 状态下的冷启动，`boot-off completed: … controller 51cacb56db50`。回滚：OFF 之后 `sudo python3 -I upgrade.py --rollback <这次的备份目录>`。

本机实录（2026-12-09，+08:00；改动本机的命令由用户在自己的终端执行，独立代理只读核对已安装文件与前后两次启动的 journal，Claude Code 另外只读核对了 journal、`/proc` 和 `upgrade.py --list`）。用户在 `WIKI/WSL_TUN` 目录用 `scripts/xq-proxy/…` 路径执行，顺序为 OFF、`--check`、`--install`、`--expect off`、ON、`SIGHUP` 前后各查一次 MainPID、`--expect on`；上面命令块中的 `xq_proxystatus` 和 `journalctl -u` 没有执行，第 7 步的 journal 是事后从持久 journal 读出的：
1. `sha256sum -c SHA256SUMS` 全部 27 项 OK。
2. 19:06:28 修订 C 的 OFF：`off completed: … (17 rules, 2 routes, guard table deleted, core stopped); controller 072373a8e6c1`，`直连出口 IP：<直连出口 IP>`，退出码 0。
3. `--check` 返回 0：计划替换控制器 `072373a8e6c1…` → `51cacb56db50…` 和 `xq-proxy.service` `a8eeb9fecf95…` → `db2771ef112a…`，启动复位单元和 `proxy.bash` 不变，需要 `daemon-reload`，干净的 OFF。
4. 19:06:47 `--install` 返回 0：备份 `/var/backups/xq-proxy-before-upgrade-20261209T110647Z-41fd7157`，替换控制器与 `xq-proxy.service`，执行 `systemctl daemon-reload`，四个文件回读、`systemd` 单元加载、能力与 `prepare`/`attach` 核对、新版控制器 `status` 和干净 OFF 均通过；journal `upgrade installed: xq-proxyctl 51cacb56db50…, xq-proxy.service db2771ef112a…; daemon-reload; backup /var/backups/xq-proxy-before-upgrade-20261209T110647Z-41fd7157`。
5. `host-accept.py --expect off`：13 条 PASS，退出码 0（部署指纹 `51cacb56db50`、`db2771ef112a`）。
6. 19:07:01 第一次 ON 返回 0（走真实 `POST /dns-query` 预检）：配置检查正常、默认 DNS 成功、`公网出口 IP：<代理出口 IP>`，核心 `MainPID 94202`；journal `on completed: configuration and default DNS healthy; controller 51cacb56db50`。
7. 19:07:07 执行 `sudo systemctl kill -s HUP xq-proxy.service`：服务 journal 记录 `Sent signal SIGHUP to main process 94202 (sing-box) on client request.` 与 `ERROR[0007] reload service: decode config at stdin: unexpected end of JSON input: row 1, column 0`，再次查询 `MainPID` 仍为 `94202`；紧接着运行 `host-accept.py --expect on`，22 条 PASS，退出码 0。重载被拒绝（上面那行 journal），选路仍经 `xq-tun` 和表 `20260`，说明 TUN 和 `attach` 装的路由没有被重建或丢失；MainPID 不变本身说明不了这一点，旧单元收到 `SIGHUP` 时也在同一进程内重载、重建 TUN。
8. ON 状态下重启 WSL（给用户的步骤是在 Windows 执行 `wsl --shutdown`，实录里没有这条命令）：重启前 `xq-proxyctl` 的最后一条是 19:07:01 的 `on completed`，19:08:04 关机流程停止核心；19:09:03 虚拟机冷启动（`uptime -s`，新 `boot_id` `892665c4-…`）：
   - 主机环境核对：`echo "$PATH" | tr : '\n' | grep -c '^/mnt/'` 为 `0`；`command -v node npm npx code explorer.exe` 分别解析到 `/run/user/1000/fnm_multishells/.../bin/{node,npm,npx}` 与 `/home/wsl/.local/bin/{code,explorer.exe}`；`ip -br link show` 仅 `lo`、`eth0`（此前跑 VPS `core-check.py` 产生的 `dummy0` 已消失）。
   - 启动复位核对：19:09:07 `journalctl -b -t xq-proxyctl` 记录 `boot-off completed: owned DNS mappings, routes and guard removed (0 rules, 0 routes, guard table absent, core not running); controller 51cacb56db50`；`xq_proxystatus` 为已关闭、返回 0。
9. 19:09:50 重启后执行 `xq_proxyon` 返回 0（`公网出口 IP：<代理出口 IP>`，`on completed: … controller 51cacb56db50`），`host-accept.py --expect on` 22 条 PASS、0 FAIL、0 UNVERIFIED，退出码 0。
10. 重启后 Claude Code 只读核对：核心 `/proc/602/cmdline` 为 `/usr/bin/sing-box run -c stdin`，标准输入指向 `/etc/xq-proxy/sing-box.json`（0644 root:root）；`systemctl show` 为 `StandardInput=file`、`NRestarts=0`、`NeedDaemonReload=no`；普通用户 `xq-proxyctl status --quick` 返回 0，`--fingerprint` 为 `51cacb56db50`、`db2771ef112a`、`5c71563b0b72`；`upgrade.py --list` 返回 0，升级备份 5 个，这次的为 `2026-12-09 修订 C → 2026-12-09 修订 D | 文件：xq-proxyctl, xq-proxy.service | 结果：installed`，首次安装备份按第 16 条标为“旧版 install.py 的记录没有完成标记，按开机复位单元和 .bashrc 推断”。

没有做或没有观察到的：冷启动后首次 ON 前的直连 `getent`/`curl` 和第二终端检查没有重做（3 小时前修订 C 冷启动后做过，修订 D 没有改这些路径）；重复 `xq_proxyon` 不重启核心的检查没有做（修订 C 也没有做，最近一次是 2026-12-05 修订 B，MainPID `342078` 不变）；ON 状态下没有运行完整的 `xq_proxystatus`（ON 自己的配置检查和默认 DNS 探测、两次 ON 验收和 Claude Code 的 `status --quick` 都通过）；`upgrade.py` 打印的最后一步（OFF 后状态干净）没有做，保持 ON，所以修订 D 的 `xq_proxyoff` 还没有在宿主上拆过 ON 状态（19:06:28 的 OFF 是修订 C 的，19:09:07 的 `boot-off` 面对的是冷启动后空的内核）；没有做 `--rollback` 回滚演练。

## 2026-12-09 修订（修订 C）与验收

**状态：2026-12-09 15:55（+08:00）由用户在 `workpcchris` 用 `upgrade.py --install` 从修订 B 原地升级（只替换控制器，备份 `/var/backups/xq-proxy-before-upgrade-20261209T075525Z-2ef8a013`），OFF 13 条、ON 22 条 PASS；ON 状态下 `wsl --shutdown` 冷启动后 `boot-off` 由修订 C 复位为 OFF，root 下命名空间测试通过，保持健康 ON。**

| 受管文件 | 2026-12-05 修订（修订 B） | 2026-12-09 修订（修订 C） |
| --- | --- | --- |
| `xq-proxyctl` → `/usr/local/sbin/xq-proxyctl` | `a77a5d894e086bff364f2dbdecb58ebec5a6fded1f677ef194e0f70be7b1d882` | `072373a8e6c1f20ae80e5548fd6d4fce1e8603924bad48922b442a1075e6cf9a` |
| `xq-proxy.service` | `a8eeb9fecf9561930aa1fadbad0abfcd9454ffa2dd1a0af7a7ff05684ce586eb` | 不变 |
| `xq-proxy-boot.service` | `5c71563b0b722546bc3995f06f345c02d6d311565233ed39368d97e1be3560e4` | 不变 |
| `proxy.bash` → `~/.config/xq/proxy.bash` | `1a42807ada7fdd57cc6417cec032ef1c4a746ada072efbb6d3e1203b263558c0` | 不变 |

主要变更（细节见[脚本说明的“2026-12-09 修订 C”](../WSL_TUN/scripts/xq-proxy/README.md#2026-12-09-修订-c)，来由见 [TUN 方案对比](../TUN方案对比.md) WSL 清单第 13–15 条）：
1. **损坏状态下的 OFF 先停止 DNS 改写**（第 13 条）：`state.json` 改名留存后，OFF 用 `xq-proxy` 账号的 UID 载入停止形态的规则（UID 不写进记录）；没有账号或没有网关时只删除 `dns_nat_output` 链。修订 B 在查询多时删不完映射、OFF 返回 1。另补第 20 条一项：改名与写入恢复记录之间被中断时补完恢复记录。
2. **失败记录挡住升级，直到回滚核验收尾**（第 14 条）：`rolling-back`、`rollback-failed`、`restore-failed` 挡住 `--check` 和 `--install`；`--rollback` 放回、需要时重载、逐个核对文件和 systemd 之后才记 `rolled-back`，文件和 systemd 已恢复时只核对并收尾；`--install` 的自动恢复也核对 `NeedDaemonReload`。
3. **宿主验收的防直连 TCP 按证据判定**（第 15 条）：PASS 要有本机发来的 ICMP 3/13（或 `EPERM`、`EACCES`），并且探测前后 `eth0` 上都没有 `1.1.1.1` 的邻居条目；证据不足记 UNVERIFIED，耗时只作提示。用法错误退出码改为 3。

验证范围（2026-12-09，由 Claude Code 运行，没有 root；“只由测试覆盖”的项目没有在宿主上演练）：
- 离线：控制器 186 项、升级工具 98 项、安装器 27 项、`proxy.bash` 8 项、`host-accept.py` 61 项，全部 OK。新增测试在修订 B 的代码上失败。
- “修好后能继续升级”：第 13 条，OFF 从改名留存的记录收敛之后，`upgrade.py` 的 `off_residue()` 是干净的 OFF，`--check` 通过、`--install` 完成；第 14 条，失败记录挡住升级 → `--rollback` 核验 → 收尾为 `rolled-back` → `--check` 返回 0 → `--install` 完成。两条都只由测试覆盖。
- rootless `netns-check.py` 39 条 PASS、1 条 SKIPPED；rootless `test_upgrade.py --netns` 7 项 OK（1 项跳过）。第 13 条在真实内核上的实验见脚本说明的测试一节。
- 变异：36 处，35 处有测试失败，1 处等价。独立代理对抗审查未发现生产代码缺陷，检出并修复了 `test_dns_reliability.py` 新增 `upgrade_view()` 在非 `0022` `umask` 下未显式 `chmod` 模拟目录的 1 处测试环境问题。
- 宿主只读：修订 B 运行时执行修订 C 的 `host-accept.py --expect on`，22 条 PASS。
- root（用户运行，2026-12-09 重启后）：`netns-check.py` 44 条 PASS、0 条 SKIPPED；`test_upgrade.py --netns` 7 项 OK。

### 部署步骤（2026-12-09 已由用户执行）

改动网络或已安装文件的命令（`xq_proxyoff`、`--install`、`xq_proxyon`）要在用户自己的终端执行，不要在依赖本机网络的会话（例如 Claude Code）里执行。每一步记下时间和退出码。

```bash
cd ~/vpsinit/WIKI/WSL_TUN && sha256sum -c SHA256SUMS          # 只读：源文件是已审阅的版本
sudo python3 -I scripts/xq-proxy/upgrade.py --list; echo rc=$?   # 只读：不能有 rolling-back、rollback-failed、restore-failed
xq_proxyoff; echo rc=$?                                       # 改动网络：由修订 B 恢复普通网络
xq_proxystatus; echo rc=$?                                    # 应为已关闭，没有“检查异常”行
sudo python3 -I scripts/xq-proxy/upgrade.py --check; echo rc=$?
sudo python3 -I scripts/xq-proxy/upgrade.py --install; echo rc=$?
python3 -I -B scripts/xq-proxy/tests/host-accept.py --expect off; echo rc=$?
xq_proxyon; echo rc=$?                                        # 改动网络：新控制器第一次 ON
python3 -I -B scripts/xq-proxy/tests/host-accept.py --expect on; echo rc=$?
```

预期：`--check` 计划只替换控制器（`a77a5d89…` → `072373a8…`），两个单元和 `proxy.bash` 不变，不需要 `daemon-reload`，没有“未收尾”或“不能再回滚的失败记录”一行；`--install` 备份到新的 `/var/backups/xq-proxy-before-upgrade-<UTC>-<8 位十六进制>`，只替换控制器；OFF 验收 13 条 PASS，部署指纹显示 `072373a8e6c1`；第一次 ON 的 journal 为 `on completed: configuration and default DNS healthy; controller 072373a8e6c1`；ON 验收 22 条 PASS，防直连 TCP 一行写明本机 ICMP 3/13 和没有邻居条目。若这一行是 UNVERIFIED（退出码 2），原样记下，不算通过。

之后建议：保持 ON，在 Windows 执行 `wsl --shutdown` 后重新进入，先不 ON：`xq_proxystatus` 应为 OFF，`sudo journalctl -b -t xq-proxyctl --no-pager` 中应有 `boot-off completed: … controller 072373a8e6c1`；再 ON 并做第二终端检查。修订 B 的 `boot-off` 一直没有观察到（2026-12-04 之后没有重启过），部署修订 C 后就无法再观察，记为被修订 C 取代。root 下的两项命名空间测试：`sudo unshare --net python3 -I -B tests/netns-check.py`（修订 B 为 44 条 PASS）和 `sudo unshare --net python3 -I -B tests/test_upgrade.py --netns`（预期 7 项 OK），在 `scripts/xq-proxy` 目录运行。

本机实录（2026-12-09，+08:00；改动本机的命令由用户在自己的终端执行，Claude Code 只读核对，本地日志 `/home/wsl/xq-verify/revision-c-2026-12-09.log`）：
1. `sha256sum -c SHA256SUMS` 全部 OK。升级前没有单独执行 `--list`：修订 C 的 `--check` 遇到能回滚的未收尾记录会拒绝、遇到不能再回滚的会列出，两者都没有出现。
2. 15:55:04 修订 B 的 OFF：`off completed: … (17 rules, 2 routes, guard table deleted, core stopped); controller a77a5d894e08`，`直连出口 IP：<直连出口 IP>`；`xq_proxystatus` 为已关闭，返回 0。
3. `--check` 返回 0，计划与预期一致：只替换控制器 `a77a5d894e08…` → `072373a8e6c1…`，不需要 `daemon-reload`，干净的 OFF，没有失败记录行。
4. 15:55:25 `--install` 返回 0：备份 `/var/backups/xq-proxy-before-upgrade-20261209T075525Z-2ef8a013`，回读、能力核对、新控制器 `status` 和干净 OFF 都通过；journal `upgrade installed: xq-proxyctl 072373a8e6c1…`。
5. `host-accept.py --expect off`：13 条 PASS，退出码 0（部署指纹 `072373a8e6c1`）。
6. 15:55:43 第一次 ON 返回 0：配置检查正常、默认 DNS 成功、`公网出口 IP：<代理出口 IP>`；journal `on completed: configuration and default DNS healthy; controller 072373a8e6c1`。
7. `host-accept.py --expect on`：22 条 PASS，退出码 0；防直连 TCP 一行为 `SO_BINDTODEVICE：EHOSTUNREACH No route to host（0.0s）；本机拒绝（ICMP 3/13 来自 172.24.41.203），eth0 上没有 1.1.1.1 的邻居条目`。
8. 15:57:35 重启前只读基线（Claude Code）：`boot_id` `55dd5061-…`（2026-12-04 17:58 以来没有重启过），核心 MainPID 479505，`status --quick` 为 ON，指纹 `072373a8e6c1`，journal 最后一条是上面的 `on completed`；新的交互式 bash 中 `xq_proxystatus --quick` 返回 0、`getent ahostsv4 ip.sb` 有地址。
9. ON 状态下在 Windows 执行 `wsl --shutdown`。16:01:54 虚拟机冷启动（新 `boot_id` `05d79ead-…`）。ON 之前：`xq_proxystatus` 已关闭、返回 0；`getent ahostsv4 ip.sb` 和直连 `curl -4 https://icanhazip.com`（`<直连出口 IP>`）都成功；`journalctl -b -t xq-proxyctl` 为 16:01:57 `boot-off completed: owned DNS mappings, routes and guard removed (0 rules, 0 routes, guard table absent, core not running); controller 072373a8e6c1`。冷启动后内核本来是空的，计数为 0；重启前最后一条是 ON、重启后为 OFF，证明复位。
10. 重启后 `xq_proxyon` 返回 0，`host-accept.py --expect on` 22 条 PASS；`upgrade.py --list` 返回 0，升级备份 4 个、首次安装备份 1 个，新备份为 `2026-12-05 → 2026-12-09 | 文件：xq-proxyctl | 结果：installed`；root 下 `netns-check.py` 44 条 PASS、`test_upgrade.py --netns` 7 项 OK；另一个终端 `xq_proxystatus --quick`（ON，核心 MainPID 632）和 `getent ahostsv4 ip.sb` 正常。

没有做或没有观察到的：重复 ON 时核心 MainPID 不变的检查没有做；修订 B 的 `boot-off` 从未观察到，已被修订 C 取代；损坏 `state.json` 的 OFF 和失败记录的收尾只由测试覆盖，没有在宿主上演练；没有做回滚演练。

某一步失败时：`--install` 失败会自动恢复，打印 `已恢复本次替换前的文件…`，或者留下 `restore-failed` 记录；修订 C 起，这种记录挡住 `--check` 和 `--install`，排除原因后执行它给出的 `--rollback <备份>`，核验通过后 `--check` 恢复返回 0。`xq_proxyoff` 本身失败时用 `sudo /usr/local/sbin/xq-proxyctl off`，最后的办法是在 Windows 重启 WSL（`boot-off`）。

## 2026-12-05 修订（修订 B）与验收

**状态：2026-12-05 20:44（+08:00）在 `workpcchris`（Ubuntu 24.04，WSL2）上用 `upgrade.py --install` 从 2026-12-04 修订 A 原地升级，完成 OFF（13 PASS）与 ON（22 PASS）全项验收，保持健康 ON。**

| 受管文件 | 2026-12-04 修订（修订 A） | 2026-12-05 修订（修订 B） |
| --- | --- | --- |
| `xq-proxyctl` → `/usr/local/sbin/xq-proxyctl` | `6b45c3c2b2e197204f036e877d95eeda73bff03b51b4c0b38b5481a201bbc4be` | `a77a5d894e086bff364f2dbdecb58ebec5a6fded1f677ef194e0f70be7b1d882` |
| `xq-proxy.service` | `a8eeb9fecf9561930aa1fadbad0abfcd9454ffa2dd1a0af7a7ff05684ce586eb` | 不变 |
| `xq-proxy-boot.service` | `5c71563b0b722546bc3995f06f345c02d6d311565233ed39368d97e1be3560e4` | 不变 |
| `proxy.bash` → `~/.config/xq/proxy.bash` | `d20218c94525aa320e822678f245ca1b3263cbcaff07caff9b8c870e3a191305` | `1a42807ada7fdd57cc6417cec032ef1c4a746ada072efbb6d3e1203b263558c0` |

主要变更：
1. **损坏 `state.json` 跨中断可重入恢复**：`set_aside_state()` 在改名留存损坏文件（普通文件用 `os.link` 零空窗，目录/符号链接走 `os.rename`）的同时原子写入并 `fsync` 持久恢复凭据（`phase='disabling'`、`unreadable_recovery=True`、`dns_zone=20262`、`dns_mark=0x02000000`），使首次 OFF 在任意步骤中断后第二次 OFF 仍能完整清理自有映射与无标记残留、保留外来连接，中途 `on()`/`prepare()`/`recovery_hint()` 均失败关闭。
2. **systemd 状态精确查询与下次开机复位独立诊断**：`core_unit_state()` 改用 `systemctl show --property=ActiveState --property=SubState xq-proxy.service`，D-Bus/查询失败时 `status` 报 `OFF，但无法核实是否还有残留`（返回 `1`）并拒绝干净 ON，过渡态计入残留/未稳定；`boot_unit_issues()` 与 `host-accept.py` `check_boot_unit` 独立核对 `xq-proxy-boot.service` 的加载路径、启用状态与 drop-in，异常时单独提示且使独立 `status` 返回 `1`，不阻断当次 `on`/`off`/`boot-off`（`off` 不额外查询启动复位单元）。
3. **IPv6 选路证据收紧**：`host-accept.py` 的 `check_ipv6` 仅对明确的内核不可达应答记 `PASS`，权限/语法/工具错误记 `UNVERIFIED` 且继续执行真实 IPv6 TCP 连接探测。
4. **普通用户免密码日常查询与只读备份清点**：`xq-proxyctl fingerprint`、`status --fingerprint` 与 `status --quick` 允许普通用户免密码运行（不碰 root 状态目录、控制锁、`/proc/1/ns/net` 与 journal，`--quick` 首行声明未核查 `nft`/`conntrack` 的边界并同时校验运行期标记、单元状态、专用账号、策略路由/路由表与内核选路）；`proxy.bash` `xq_proxystatus` 支持 `--local`、`--quick`、`--fingerprint`；`upgrade.py` 新增只读 `--list`（校验清单与副本权限属主、字段类型且防符号链接跟随，单列首次安装备份）。

测试、变异验证与本机部署实录（2026-12-05）：
- **离线与隔离验证**：控制器 180 项、升级器 82 项、安装器 27 项、`proxy.bash` 8 项、`host-accept.py` 46 项全部 OK；针对修订 B 新逻辑的 20 个单点变异体 **20/20（100%）杀死**；`netns-check.py` rootless 39 PASS / 1 SKIPPED、root 44 PASS / 0 SKIPPED，`test_upgrade.py --netns` rootless/root 各 6 项 OK；两轮独立设计/代码走读发现项全部修复。
- **本机升级与验收（20:44:34–20:44:48 +08:00）**：
  1. 升级前 `upgrade.py --list` 返回 0（2 个升级备份、1 个首次安装备份）；执行 `xq_proxyoff` 进入干净 OFF（输出 `直连出口 IP：<直连出口 IP>`，日志 `off completed: … (17 rules, 2 routes, guard table deleted, core stopped); controller 6b45c3c2b2e1`）。
  2. `upgrade.py --check` 通过（计划替换 `xq-proxyctl` 与 `proxy.bash`，两个单元不变、无需 `daemon-reload`）；20:44:37 `--install` 备份至 `/var/backups/xq-proxy-before-upgrade-20261205T124437Z-e666ee68` 并原子替换、回读与能力核对通过。
  3. 升级后 OFF 态运行 `tests/host-accept.py --expect off`：**PASS 13，FAIL 0，UNVERIFIED 0（退出码 0）**（含新增 `开机复位单元 xq-proxy-boot.service — loaded / enabled` 与 4 项新版指纹）。
  4. 新交互式 `bash -ic` 验证：`xq_proxystatus --bad-arg` 返回 `2`；执行 `sudo -k` 清空凭据缓存后，普通用户免密码 `xq_proxystatus --fingerprint`（`a77a5d894e08`）与 `xq_proxystatus --quick`（OFF 态）均返回 `0`。
  5. 新版首次 `xq_proxyon` 返回 `0`（输出 `公网出口 IP：<代理出口 IP>`，日志 `on completed: configuration and default DNS healthy; controller a77a5d894e08`）；重复 `xq_proxyon` 核心 MainPID 保持 `342078` 不变；`sudo -k` 后免密码 `xq_proxystatus --quick`（ON 态）与 `--fingerprint`、带 `sudo` 的 `--local` 与完整 `xq_proxystatus` 全部返回 `0`。
  6. ON 态运行 `tests/host-accept.py --expect on`：**PASS 22，FAIL 0，UNVERIFIED 0（退出码 0）**；第二新交互式终端 `xq_proxystatus --quick && getent ahostsv4 ip.sb` 解析正常；升级后 `upgrade.py --list` 准确列出全部 3 个升级备份（对较早的 `768bdda7` 自动给出从新到旧回退顺序提示）与 1 个首次安装备份，退出码 `0`。本次两个 systemd 单元未变且上一版已验证冷启动 `boot-off`，未单独重复重启 WSL（留待下一次正常重启一并核对 `controller a77a5d894e08` 的 `boot-off` 与重启后首次 ON 前的直连记录）。

## 2026-12-04 修订（修订 A）与验收

**状态：2026-12-04 在第二台 WSL 机器（Ubuntu 24.04，内核 `6.18.58.1-microsoft-standard-WSL2`，systemd 255）上用 `upgrade.py --install` 从 2026-11-28 修订原地升级、演练 `--rollback` 后再升级，完成 OFF 与 ON 全项验收。**

| 受管文件 | 2026-11-28 修订 | 2026-12-04 修订（修订 A） |
| --- | --- | --- |
| `xq-proxyctl` → `/usr/local/sbin/xq-proxyctl` | `a744affb0ad67a346c80622f0a85a247aa9a4a2e4d9ee7ea0a7a86321781ab78` | `6b45c3c2b2e197204f036e877d95eeda73bff03b51b4c0b38b5481a201bbc4be` |
| `xq-proxy.service` | `0014f835a33806e2086581796cff53fc835c17add212ed8b4505cfdc7c3f29c6` | `a8eeb9fecf9561930aa1fadbad0abfcd9454ffa2dd1a0af7a7ff05684ce586eb` |
| `xq-proxy-boot.service` | `5c71563b0b722546bc3995f06f345c02d6d311565233ed39368d97e1be3560e4` | 不变 |
| `proxy.bash` → `~/.config/xq/proxy.bash` | `b581cc3edfdeb8c2ddc31e427929aab6f0375aef9f37061b99e5baba423a2d9c` | `d20218c94525aa320e822678f245ca1b3263cbcaff07caff9b8c870e3a191305` |

主要变更（吸收 Docker TUN 与 VPS 用户级 TUN 的设计并结合实机发现）：

1. **核心配置拒绝公网 ICMP（A1）**：`config(s)` 的 `route.rules` 增加 `{"network": ["icmp"], "action": "reject"}`。升级前 ON 状态 `ping 203.0.113.1`（RFC 5737 不可路由保留地址）由 gVisor 栈伪造回包（0% 丢包、0.3–3 ms）；升级后诚实拒绝（`+2 errors, 100% packet loss`），私网网关 `ping` 仍走 `eth0` 0% 丢包。
2. **干净 ON 前验证真实 DoH 路径并修掉 SOCKS5 短读（A2）**：`SOCKS_PROBE` 循环读满 2 字节握手；干净 OFF → ON 使用 `DOH_PROBE`（8 秒总时限：SOCKS5 握手 → CONNECT `1.1.1.1:443` 完整应答 → `cloudflare-dns.com` TLS 证书校验 → DoH 查询并校验 DNS 应答与非截断标志），Karing 开着但节点已死时在改动网络前直接拒绝开启。
3. **内核实际选路与部署文件权限检查（A3、A12）**：`status` 在规则与路由齐全后用 `ip -N -j -4 route get` 校验非核心 UID 到公网、私网网关、网关 TCP/UDP 53 以及核心 UID 到 Karing 的真实选路（防止优先级 < 18388 的外来规则截流而不自知），并自顶向下校验控制器、单元、核心二进制、配置与状态目录非符号链接且仅 root 可写。
4. **区分“确实不存在”与“无法核实”（A4）**：`guard_loaded()` 改用 `nft -j list tables`，失败或输出异常一律抛错；`route_issues`、`off_residue` 改用会报错的 `rules()`，干净 OFF 判定遇到列举失败立即拒绝开启（不误入先装守卫分支）；`run()` 将 `TimeoutExpired` 转为可读的 `RuntimeError`。
5. **配置校验前移、核心自愈与多次 UID 变更保护（A5–A10）**：修复式 ON 先 `check_candidate_config(s)` 通过再覆盖配置；`prepare` 单次读取配置文件并核对内容等于 `config(load())`；`replaced_uids` 集合跨多次核心账号重建与中途中断保留全部待替换旧 UID，彻底消除 `18401` 孤儿规则；干净 ON 预检同名 `xq-tun` 未被占用；`xq-proxy.service` 改为 `Restart=always`、`RestartSteps=5`、`RestartMaxDelaySec=60`、`StartLimitIntervalSec=0`（保留 `ConditionPathExists`）；`state.json` 损坏或为悬空链接时，OFF 与 `boot-off` 将其改名为 `state.json.unreadable-<UTC>-<随机>` 留存并按固定值清理。
6. **易用性、工具加固与宿主只读验收脚本（A11、A13、A14、T4）**：`proxy.bash` 的 `xq_proxyon` 返回码以控制器为准、优先查 `icanhazip.com`、补清 `ftp_proxy`/`FTP_PROXY`；控制器新增 `status --local` 与 `status --fingerprint`（及 `fingerprint`）；`off completed` 记录清理数量；`upgrade.py` 调整重启验收顺序至 ON 状态并为 `--rollback` 增加信号保护与 `rolling-back` 续作；`install.py` 补齐空输出拦截；新增无需 root 的只读宿主验收脚本 `tests/host-accept.py`（含绑定物理网卡的 TCP + UDP 双重防直连探测）。

测试、变异验证与审查：
- 离线回归：控制器 176 项（含全命令失败与生效后中断的双重故障注入收敛测试）、升级器 81 项、安装器 27 项、`proxy.bash` 8 项、`host-accept.py` 44 项全部 OK。
- 变异测试：对新增与修改逻辑构造 70 个单点变异体（首轮 60 个杀死 47 个，补齐断言并修复独立审查发现后复测 23 个全部杀死），**70/70（100%）杀死**。
- 隔离网络命名空间测试：`netns-check.py` rootless 39 条 PASS / 1 条 SKIPPED，root 44 条 PASS / 0 条 SKIPPED；`test_upgrade.py --netns` rootless/root 各 6 项 OK；宿主接口、策略路由与仓库文件属主零变动。
- 独立对抗式代码审查：发现的 1 条 blocker（跨两次核心 UID 重建且首次中断在规则替换与保存之间时的孤儿规则）、6 条 should-fix 与 5 条 nit 全部修复并纳入回归与变异测试。

本机升级、回滚演练与验收实录（2026-12-04 17:32–17:46 +08:00）：
1. ON 状态下只读运行 `upgrade.py --check`：准确识别已安装的 2026-11-28 版本并给出替换计划，因处于 ON 拒绝改动（退出码 1）。
2. 执行 `off` 后进入干净 OFF，`upgrade.py --check` 通过（退出码 0）；17:37:45 `--install` 备份至 `/var/backups/xq-proxy-before-upgrade-20261204T093745Z-85d9f3f5` 并原子替换三个文件、`daemon-reload`、校验通过。
3. OFF 状态下运行 `python3 -I -B scripts/xq-proxy/tests/host-accept.py --expect off`：**PASS 12，FAIL 0，UNVERIFIED 0（退出码 0）**，直连 `icanhazip.com` HTTP 200（`<直连出口 IP>`）。
4. **回滚演练（首次在真实宿主执行）**：`upgrade.py --rollback /var/backups/xq-proxy-before-upgrade-20261204T093745Z-85d9f3f5` 成功恢复 2026-11-28 的三个文件（`a744affb0ad6…`）并重载校验通过；随后 17:37:47 再次 `--install`（备份 `/var/backups/xq-proxy-before-upgrade-20261204T093747Z-768bdda7`）升回 2026-12-04 修订。
5. 开启与自愈验收：从干净 OFF 执行 `xq_proxyon`（通过 `DOH_PROBE` 全链路预检），输出 `公网出口 IP：<代理出口 IP>`；重复 `xq_proxyon` 核心 MainPID 不变（`84726` → `84726`）；`status --fingerprint` 与 `status --local` 均正常返回 0；执行 `sudo systemctl kill -s KILL xq-proxy.service` 模拟核心崩溃，systemd 自动退避重启为新进程（`85504`，`NRestarts=1`），经 `prepare` 校验配置、`attach` 挂回路由后 `status` 返回 0；执行交互式 `xq_proxyoff` 输出 `直连出口 IP：<直连出口 IP>`（日志记录 `off completed: … (17 rules, 2 routes, guard table deleted, core stopped); controller 6b45c3c2b2e1`），等待 3 秒确认核心保持 `inactive` 不再自启；再次 `xq_proxyon` 恢复健康 ON。
6. ON 状态下运行 `python3 -I -B scripts/xq-proxy/tests/host-accept.py --expect on`：**PASS 21，FAIL 0，UNVERIFIED 0（退出码 0）**（升级前唯一失败的 `203.0.113.1` 公网假 ping 已变为 `PASS`，绑定 `eth0` 的 TCP 与 UDP 防直连、DNS 接管、私网直连、HTTPS 与 UDP STUN 出口一致性及四项部署指纹全部通过）。
7. **冷启动复位验收**：保持 ON（最后一条日志为 17:45:41 `on completed`）由用户在 Windows 执行 `wsl --shutdown`；17:58:33 虚拟机冷启动（新的 `boot_id`），17:58:36 `boot-off completed: owned DNS mappings, routes and guard removed (0 rules, 0 routes, guard table absent, core not running); controller 6b45c3c2b2e1`。计数为 0 是因为冷启动的内核没有任何残留；ON 被复位以“重启前最后为 `on completed`、重启后 `xq_proxystatus` 为已关闭”为证。随后用户 `xq_proxyon` 健康（`公网出口 IP：<代理出口 IP>`），`xq-proxy-boot.service` 与 `xq-proxy.service` 均为 `active`，`host-accept.py --expect on` 仍为 21 项 PASS。冷启动之后的 OFF 联网检查没有单独做（升级前 OFF 态的 `host-accept.py --expect off` 已覆盖直连）。

## 2026-11-28 修订（2026-11-29 部署到本机）

**状态：2026-11-29 00:33:05 用 `upgrade.py --install` 部署到本机，00:33:16–17 第一次 ON，00:33–00:46 验收，本页前面各节描述的就是它。** 部署前本机运行 2026-11-27 修订（2026-11-28 02:18:37 部署，03:23 验收，见“2026-11-28 部署与验收”）；在此之前这一修订没有在任何宿主上执行过 ON/OFF。部署由用户在自己的终端用 `upgrade.py` 从干净的 OFF 执行，步骤见下面的“部署与验收步骤（2026-11-29 已执行）”，经过和结果见“2026-11-29 部署与验收”。

修订依据：

- 用户 2026-11-28 的决定，原话：“TUN方案不能影响docker … DOCKER内服务自己来定义代理即可, TUN不接管DOCKER.”；“开代理时访问私网地址怎么处理, 像 VPS 方案那样从 eth0 直接走. 开代理时放行"由 Windows 发起的连接"的回包，这样经 WSL IP 也能访问 WSL 里的服务. 其他的按你的推荐执行”。
- “其他的”按 Claude Code 的建议：DNS 仍全部接管，另由策略路由兜底；按 Gemini 审查中核实的几条加固（C1、C2、C3、C8、C10a）；改正控制器中关于 IPv6 的不准确说法：`attach_routes()` 的注释和 `disable_tun_ipv6()` 的文档字符串（见“2026-11-27 修订（2026-11-28 部署到本机）”的 attach 一条），以及表 `20260` 的 IPv6 不可达默认路由的作用（它挡不住绑定了设备的 IPv6 查询，这些查询落到主路由表；WSL NAT 下主路由表没有 IPv6 默认路由，剩下的由防直连规则拒绝）。
- 下午的观察：冷启动之后 `eth0` 的路由器请求计入末尾 reject（不是泄漏）。审查和观察都见“2026-11-28 下午：冷启动观察与 Gemini 审查”。

| 受管文件 | 2026-11-27 修订（本机运行到 2026-11-29 00:33） | 2026-11-28 修订（2026-11-29 00:33:05 起本机运行，部署后核对一致） |
| --- | --- | --- |
| `xq-proxyctl` → `/usr/local/sbin/xq-proxyctl` | `13d565953691edf55f28845e2d86b415f7b9db5cfc37bc9631aa9bfadeb6be5e` | `a744affb0ad67a346c80622f0a85a247aa9a4a2e4d9ee7ea0a7a86321781ab78` |
| `xq-proxy.service` | `bb58a34dfd8f4df94b5624baf4b4ef5ace20f92ff71964f5de992a404a3b97e0` | `0014f835a33806e2086581796cff53fc835c17add212ed8b4505cfdc7c3f29c6`（新增 `ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare`） |
| `xq-proxy-boot.service` | `5c71563b0b722546bc3995f06f345c02d6d311565233ed39368d97e1be3560e4` | 不变（2026-11-14 以来没有改过） |
| `proxy.bash` → `~/.config/xq/proxy.bash` | `7497fe2cdac850694e68e4b23867b87223638bf9c46433db33c58f6ba5928799` | `b581cc3edfdeb8c2ddc31e427929aab6f0375aef9f37061b99e5baba423a2d9c`（2026-11-14 以来第一次改动） |

`install.py`、`upgrade.py` 和各测试文件（新增 `tests/test_proxy_bash.py`）的校验值见 [SHA256SUMS](../WSL_TUN/SHA256SUMS)。机制细节、完整的规则清单和已知限制见 [脚本说明](../WSL_TUN/scripts/xq-proxy/README.md)。

### 与 2026-11-27 修订的差异

| 项目 | 2026-11-27 修订（升级前） | 2026-11-28 修订（2026-11-29 起本机运行） |
| --- | --- | --- |
| 接管范围 | 策略规则 18402 `lookup 20260` 不限入口设备，转发的流量（Docker 网桥、其他网络命名空间）也进入 TUN；`forward` 链只放行进出 `xq-tun` 的 IPv4，其余拒绝 | 只接管 WSL 根网络命名空间自己发出的流量：新的规则都带 `iif lo`，转发的流量按主路由表走、不过滤，没有 `forward` 链。容器自己设置代理（同 VPS 方案：dockerd 用 `docker.service.d/http-proxy.conf`，容器用各自的环境变量） |
| 私网地址 | 与公网一样进入 TUN，交给 Karing | 核心以外的所有 UID 按主路由表直连（通常经 `eth0`，本机网桥上的地址经各自的接口）。范围同 VPS 方案：IPv4 `10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.0.0/16`、`224.0.0.0/4`、`255.255.255.255`；IPv6 `fc00::/7`、`fe80::/10`、`ff00::/8` |
| Windows 发起的连接 | 回包按策略路由进入 TUN，从 Windows 经 WSL IP 访问 WSL 内的服务失败（按路由推断，未实测） | 回包直接放行：Windows 宿主 `172.21.32.1` 和 `eth0` 的网段都在 `172.16.0.0/12` 内。宿主不在私网范围时 `status` 给出 `提示：` |
| DNS | 核心以外所有 IPv4 TCP/UDP 53 改送 `127.0.0.1:40`，经代理 DoH；IPv6 DNS 被拒绝 | 不变，发往私网 resolver 和 `10.255.255.254` 的也一样。新增策略规则 18388/18389：本机发出的 53 端口流量查表 `20260`（TUN 或黑洞），IPv6 为不可达，见下 |
| 策略规则 | IPv4 18400–18402，IPv6 18402；18402 为 `lookup 20260` | IPv4 18388–18395、18400–18402，IPv6 18388–18392、18402，见下；18402 改为 `iif lo lookup 20260`。旧形式的 18402 仍认作本功能的：ON 先加新规则、再删旧规则，`attach` 拒绝它，OFF 和 `boot-off` 最后删除它 |
| 防直连规则 | 五条链（含 `forward`），共 26 条规则 | 两个地址集合 `lan_v4`、`lan_v6` 和四条链（没有 `forward`）；`dns_zone_output`、`core_mark`、`dns_nat_output` 不变，`output` 链 20 条，见下 |
| IPv6 控制包 | `xq-tun` 启动时的 RS 和 `eth0` 的 RS、MLD 都计入末尾 reject | 进入 `xq-tun` 的 IPv6 由第 5 条丢弃并单独计数；没有 socket 的、发往私网的 IPv6（`eth0` 的 RS、NS、MLD）与 OFF 时一样放行（第 19 条）；末尾 reject 只计真正的异常 |
| rp_filter | 物理网卡的严格模式（`rp_filter=1`）总是报告为异常 | 只在 Karing 所在主机不在私网范围时报告；在范围内时，Karing 的回包按主路由表通过反向路径检查 |
| `status` | `代理状态：已开启（WSL 全流量）`；只阻断形态为 `…其余流量只能经 TUN 走代理，否则被拒绝` | `代理状态：已开启（公网经代理；私网直连）`；只阻断形态为 `…其余流量除私网地址外只能经 TUN 走代理，否则被拒绝`；另有三种不影响退出码的 `提示：`：Windows 宿主不在私网范围；某个接口的 IPv4 网段不在私网范围；`IPv4 转发已开启（例如 Docker）：容器和其他网络命名空间的流量与 DNS 不经代理（按设计）` |
| 完成日志 | `controller 13d565953691` | `controller a744affb0ad6` |

右列和下面的加固在 2026-11-29 本机部署和验收中实际见到的有：两个族的策略规则（18402 为 `iif lo lookup 20260`），四条链和两个集合，没有 `forward`；发往 Windows 宿主的路由经 `eth0`、发往私网的 DNS 查表 `20260`，ping 经第 11 条直连；Windows 经 WSL IP 访问 WSL 内的服务（HTTP 200）；`xq-tun` 的 RS 计入第 5 条、冷启动之后 `eth0` 的 RS 计入第 19 条，末尾 reject 为 0；新的 `status` 首行，没有 `提示：` 行；完成日志末尾的 `controller a744affb0ad6`；核心启动记录（`loaded` 为 true，`InvocationID` 与 systemd 一致）和以特权执行的 `prepare`、`attach`；新函数 `xq_proxyoff` 返回 0。Docker 等转发的流量、旧形式 18402 的替换、一次失败的 ON 之后自动重启时的 `status` 提示等只由离线和隔离测试覆盖，见“2026-11-29 部署与验收”的“没有做或没有观察到的”。

加固（编号是 Gemini 审查的条目，见“2026-11-28 下午：冷启动观察与 Gemini 审查”）：

- **核心启动记录（C1）**：核心单元新增 `ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare`。它在核心读取配置之前写 `/run/xq-proxyctl/core.json`（root 专用，0600），绑定 systemd 给这次启动的 `$INVOCATION_ID`，记下配置和二进制的摘要，`loaded` 为 false；`attach` 核对记录和摘要之后才附加路由，然后把 `loaded` 改为 true，从不写 `state.json`。ON 在 `systemctl restart` 之前删除旧记录，只有 `attach` 确认了 systemd 现在运行的这次启动才算完成（被 `ConditionPathExists` 跳过的启动不能通过）；`status` 和核心的故障判断都按这份记录。行为变化：一次失败的 ON 之后由 systemd 自动重启的核心不再完成那次 ON，`status` 显示 `上一次 xq_proxyon 没有完成；核心随后已启动并附加路由（systemd 自动重启，或该次开启在确认后被中断）。请执行 xq_proxyon 完成开启`，直到再次执行 `xq_proxyon`（2026-11-27 修订下自动重启的 `attach` 会把那次 ON 记为完成）。
- **宿主网络命名空间（C2）**：控制器的每个命令（含 `prepare`、`attach`）在不是宿主（PID 1）的网络命名空间中、或 PID 1 不是 systemd 时都拒绝执行：打印原因，journal 记 WARNING `controller refused: …`，退出 1。`install.py` 做同样的检查。
- **核心单元检查（C3）**：ON 除了要求 systemd 已加载的核心单元带 `CAP_NET_BIND_SERVICE`，还要求它以特权（`+`，`flags=privileged`）执行 `prepare` 和 `attach`，且 `NeedDaemonReload=no`，否则拒绝并提示 `请安装本版本的服务单元并执行 systemctl daemon-reload`。这要用 systemd 的 `Exec*Ex` 属性（Ubuntu 24.04 的 systemd 255 有）。`upgrade.py` 和 `install.py` 在源单元和 daemon-reload 之后已加载的单元上都检查三项能力和这两个钩子。
- **`proxy.bash`（C8）**：`xq_proxyoff` 关闭成功后打印 `直连出口 IP：…`，出口查询失败时也返回 0；`xq_proxystatus` 带参数时打印 `用法：xq_proxystatus（不带参数）` 并返回 2；`xq_proxyon` 不变。新函数只在新开的 Bash 或 `source ~/.bashrc` 之后生效。
- **状态文件（C10a）**：`atomic()` 改名之后对父目录 fsync。

工具与测试：

- `upgrade.py`：单元只改权限或属主时也执行 `daemon-reload`（systemd 按单元文件的修改时间判断它是否改动），计划中写明；IPv6 18400、18401 上的规则不算本功能的残留（任何修订都没有在那里加过 IPv6 规则）；新修订才保留的优先级（IPv4 18388–18395，IPv6 18388–18392）上有别人的规则时，报 `…已被其他规则占用；新版本开启会拒绝…`；`proxy.bash` 有新内容时，打印的下一步以 `新开一个 Bash 终端，或在本终端执行 source ~/.bashrc` 开始。
- `install.py`：同样检查宿主网络命名空间、按族的保留优先级，以及源单元和已加载单元的 `prepare`、`attach`。
- `tests/netns-check.py`：不再建 dummy 设备，只建 veth 对、网桥和 TUN，建第一个设备之前确认这三种驱动已内建或已加载，否则拒绝（自动加载模块可能在宿主建出设备，例如 dummy 模块的 `dummy0`）；新增 `lan_direct`、`windows_initiated`、`docker_bridge`、`ipv6_lan` 和 `source_route` 组，取代原来的 `forwarding` 组。
- `tests/test_proxy_bash.py` 是新文件，测 `proxy.bash` 的函数和退出码。

### 策略规则与防直连规则

策略规则（每个族每个优先级一条，写法同 `ip rule add pref <优先级> …`）：

| 族 | 优先级 | 规则 | 作用 |
| --- | --- | --- | --- |
| IPv4 | 18388、18389 | `iif lo ipproto udp dport 53 lookup 20260`、`iif lo ipproto tcp dport 53 lookup 20260` | 本机发出的 DNS 进入 TUN 或黑洞，排在私网规则之前 |
| IPv4 | 18390–18395 | `iif lo to <范围> lookup main`，范围依次为 `10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.0.0/16`、`224.0.0.0/4`、`255.255.255.255/32` | 私网直连 |
| IPv4 | 18400 | `iif xq-tun lookup main` | 不变 |
| IPv4 | 18401 | `uidrange 999-999 lookup main` | 核心 UID 用主路由表，不变 |
| IPv4 | 18402 | `iif lo lookup 20260` | 其余本机流量进入 TUN 或黑洞（原为 `lookup 20260`） |
| IPv6 | 18388、18389 | `iif lo ipproto udp dport 53 unreachable`、`iif lo ipproto tcp dport 53 unreachable` | IPv6 DNS 不可达 |
| IPv6 | 18390–18392 | `iif lo to <范围> lookup main`，范围依次为 `fc00::/7`、`fe80::/10`、`ff00::/8` | 私网直连 |
| IPv6 | 18402 | `iif lo lookup 20260` | 表 `20260` 的 IPv6 只有不可达默认路由 |

保留的优先级：IPv4 18388–18395、18400–18402，IPv6 18388–18392、18402。`iif lo` 匹配本机发出的流量的路由查询，也匹配本机收到的包的反向路径检查；转发的包按它的入口设备查询，不匹配其中任何一条，所以按主路由表走。

DNS 规则在两种情形下都需要：防直连规则在时，nat 链把被接管的查询改送 `127.0.0.1:40` 之前，`output` 钩子的出口设备已按原来的路由定下，防直连规则按它判断，只有路由进 TUN 的查询能通过（第 4 条；发往本机地址、经 `lo` 的由第 3 条放行）；如果发往私网 resolver 的查询按私网规则走主路由表，改送之后会被第 13 条拒绝。防直连规则表被清空时，它们把 53 端口留在 TUN（由核心回答）或黑洞（TUN 不在时报 `EINVAL`），发往局域网 resolver 的 DNS 不会直连。

`output` 链（由 `guard_text()` 按核心 UID 999、Windows 宿主 `172.21.32.1`、物理网卡 `eth0` 生成）：

```text
 1  oifname "lo" ip saddr 127.0.0.1 meta l4proto { tcp, udp } th sport 40 ct zone 20262 ct mark & 0x2000000 != 0 ct direction reply counter accept
 2  meta l4proto { tcp, udp } th dport 53 oifname != "xq-tun" counter reject with icmpx type admin-prohibited
 3  oifname "lo" counter accept
 4  meta nfproto ipv4 oifname "xq-tun" counter accept
 5  meta nfproto ipv6 oifname "xq-tun" counter drop
 6  meta skuid 999 ip daddr 172.21.32.1 tcp dport 4066 counter accept
 7  meta skuid 999 ip daddr 172.21.32.1 meta l4proto udp counter accept
 8  exthdr rt exists counter reject with icmpx type admin-prohibited
 9  ip option lsrr exists counter reject with icmpx type admin-prohibited
10  ip option ssrr exists counter reject with icmpx type admin-prohibited
11  meta skuid != 999 ip daddr @lan_v4 counter accept
12  meta skuid != 999 ip6 daddr @lan_v6 counter accept
13  meta skuid != 999 counter reject with icmpx type admin-prohibited
14  meta skuid 999 counter reject with icmpx type admin-prohibited
15  oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 tcp dport 4066 counter accept
16  oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 meta l4proto udp counter accept
17  oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 meta l4proto icmp ct state related counter accept
18  ip daddr @lan_v4 counter accept
19  ip6 daddr @lan_v6 counter accept
20  counter reject with icmpx type admin-prohibited
```

新增的是第 5、8–12、14、18、19 条，其余与 2026-11-27 修订相同，顺序不变。第 8–10 条在私网放行之前拒绝带源路由的包（私网放行只看第一跳）：普通进程就能给 IPv6 加 type 4 路由头，所以第 8 条对普通进程有用；设置 IPv4 LSRR/SSRR 需要 `CAP_NET_RAW`，第 9、10 条只对有特权的进程有用。第 14 条在第 18、19 条之前拒绝核心的其他包：核心的 socket 只能经 loopback、TUN 和到 Karing 的两条放行出去，到不了私网。从第 15 条起只剩没有 socket 的包：第 15–17 条是核心连接的收尾包（Karing 在私网范围内时，第 18 条本来也会放行它们）；第 18、19 条是内核发往私网的包（连接的收尾 ACK、RST、ICMP 错误，IPv6 的 RS、NS、MLD）。只阻断形态的区别与以前相同：`dns_zone_output` 开头多两条 DNS 拒绝，没有 `dns_nat_output`。

### 已知限制

完整列表见脚本说明的“已知限制”。与本机关系较大的几条：

- **私网直连的后果**：ON 时核心以外的每个 UID 都能直接到达 Windows 宿主、局域网和容器的任何端口，包括 Karing 的其他入站端口（例如本页提到的旧代理端口 `16791`）、Karing 的控制 API（如果它不只监听 loopback），以及 Windows 上其他的代理、VPN 或 DNS 服务；经它们的流量按那个服务自己的策略走，不经节点 4066。建议收紧 Windows 一侧的监听：只向 WSL 的 vEthernet 开放 4066，其他端口不开“允许局域网”，API 只绑定 `127.0.0.1`，或在 Windows Defender 防火墙中给 vEthernet (WSL) 加入站规则。
- **Docker 与其他网络命名空间**，按设计不接管：rootful 网桥、macvlan、ipvlan 网络中转发的容器流量；容器发往 `10.255.255.254` 的 DNS（由 WSL 的 DNS 通道经 Windows DNS 回答）；容器发往局域网或公共 resolver 的 DNS（直连）。下面这些在 WSL 根网络命名空间中发出，和普通进程一样被接管，路由规则无法把它们区分开：无 root 的引擎（RootlessKit、slirp4netns、pasta）、Podman 的 aardvark-dns 向上游的查询、`--network host` 的容器、使用宿主网络的 BuildKit、dockerd 自己拉镜像。审查的第 4 条（容器 DNS 绕过防直连规则）因此成了设计行为。
- **核心 UID**（本机 999）在整个虚拟机网络命名空间里都被当作核心：以 uid 999 运行的 `--network host` 容器（postgres、redis、mongo 的镜像常这样），或另一个 WSL 发行版中 UID 相同的进程，只能到达 Karing（失败关闭）。
- 网桥和其他命名空间的网段必须在私网范围内，本机与容器之间的流量、内核对其转发流量发出的 ICMP/RST 才直连；Docker 的默认地址池（172.17–172.31/16、192.168/16）在范围内。`status` 对不在范围内的已连接 IPv4 网段给出 `提示：`。
- 只接管 53 端口的 DNS：mDNS、LLMNR、NetBIOS，以及发往局域网或 Windows 一侧 resolver 的 DoT/DoH 都直连。
- 从源端口 53 连接本机的对端得不到回包（回包的目的端口是 53，被当作 DNS 处理；按代码推断，没有测试），少见。
- 防直连规则表被整体清空时：本机发往公网的流量仍进入 TUN 或黑洞（不变）；私网地址直连（与 ON 时相同）；DNS 由 18388/18389 留在 TUN（由核心回答）或黑洞（TUN 不在时 `EINVAL`），IPv6 DNS 不可达；`10.255.255.254` 是本机地址，查询仍在本机直接得到回答（原有的限制）；绑定物理网卡的 socket（`SO_BINDTODEVICE`、`IP_UNICAST_IF`）借内核的 on-link 回退越过黑洞（原有的限制；规则表在时它们被拒绝）。
- TUN 网段 `172.30.255.0/30`：转发到它的流量进入 TUN，所以其他命名空间能用到核心的 TUN（例如 `172.30.255.2` 上的 DNS，经代理回答），无害，不另加规则；TUN 不在时，本机发往它的流量按私网规则走主路由表，而不是黑洞。
- 2026-11-27 修订的这几条仍然适用：Windows 网关在 ON 期间变化只在 `status` 中报告；`conntrack -F` 之后核心已有连接的收尾包被拒（失败关闭）；`ip_unprivileged_port_start` ≤ 40 的系统不能从 OFF 开启；发往 `127.0.0.53` 的查询也被接管；在 ON 状态下停止发行版而虚拟机没有重启时，规则和路由留在共享的网络命名空间里，直到下一次 `boot-off`。

### 验证范围

2026-11-28，对仓库最终文件（上表和 `SHA256SUMS` 的 sha256）：

- 离线（`python3 -I -B`）：`test_dns_reliability.py` 159 项、`tests/test_install.py` 23 项、`tests/test_upgrade.py` 76 项、`tests/test_proxy_bash.py`（新增）8 项，全部 OK。
- 隔离命名空间：root 运行 `sudo unshare --net python3 -I -B tests/netns-check.py`，全部组 41 行 PASS、没有 SKIPPED，退出 0；无特权运行 `unshare --user --map-root-user --net python3 -I -B tests/netns-check.py`，36 行 PASS、1 行 SKIPPED（`exercise` 需要两个真实 UID），退出 0。`source_route` 组带对照证明了第 8–10 条。`tests/test_upgrade.py --netns` 无特权 6 项 OK（`/proc/1/ns/net` 的比较需要 root，跳过 1 项），`sudo unshare --net` 下 6 项 OK。
- 每次运行之后宿主不变：网络接口为 `lo`、`eth0`、`xq-tun`、`dummy0`（这个 `dummy0` 早于这些测试，见“2026-11-28 下午：冷启动观察与 Gemini 审查”；2026-11-29 00:44 的虚拟机重启后消失），策略规则仍是当时已部署的 2026-11-27 修订的规则，仓库中没有 root 所有的文件。
- 审查：设计阶段的对抗性审查（失败关闭、网络、生命周期、可行性与测试 4 个角度，46 条发现：2 blocker、26 should-fix、18 nit）已并入设计；实现之后的审查（控制器、安装与升级、测试充分性 3 个角度）没有发现泄漏或失败开放的路径，提出的 3 条 should-fix 和 7 条 nit 都已处理；它用的 91 个变异体中，89 个被测试发现，剩下 2 个由之后新增的测试覆盖。
- 部署前宿主上只做了只读核对：两个族在优先级 18388–18395 上都没有规则（第一次 ON 不会因此被拒）；两个单元从 `/etc/systemd/system` 加载，没有 drop-in，`NeedDaemonReload=no`；`systemctl show` 打印的 `ExecStartPostEx` 格式与控制器的解析一致。

### 部署与验收步骤（2026-11-29 已执行）

2026-11-29 用户按本节执行，`--check`、`--install` 的输出与下面的预计相同；结果以及与本节的出入见“2026-11-29 部署与验收”。

> **下面的命令会改动本机**：关闭和开启代理，替换 `/usr/local/sbin/xq-proxyctl`、`/etc/systemd/system/xq-proxy.service` 和 `~/.config/xq/proxy.bash`，重载 systemd，重启发行版。必须由用户在自己的终端里执行，不要在依赖本机网络的会话里执行（例如经这台 WSL 的 TUN 联网的 Claude Code、SSH 或其他远程会话）：OFF 期间经代理的连接会断开。本节写于部署之前，下面的预期输出按代码和 2026-11-28 上午那次升级写出，写时还没有在本机见过。

适用于任何已装机器的同一流程见[从零复现指南](../WSL_TUN/WSL-从零复现指南.md)第 12 节；这里按原机器写出命令和预期输出。

前提：仓库是已审阅的 2026-11-28 修订，`SHA256SUMS` 已列出新文件（在 `WSL_TUN` 目录执行 `sha256sum -c SHA256SUMS`，应全部为 `OK`）。仓库不在 `~/vpsinit` 时按实际位置设置：

```bash
XQ_WSL_TUN="$HOME/vpsinit/WIKI/WSL_TUN"
```

可选：仍为 ON 时先运行一次只读检查。它会因为代理为 ON 而拒绝（退出 1），但会列出其余问题：

```bash
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --check
```

升级（这里的 `xq_proxyoff`、`xq_proxystatus` 还是 2026-11-27 修订的旧函数）：

```bash
xq_proxyoff                                                          # 改动本机：恢复普通网络，断开经代理的连接
xq_proxystatus                                                       # 应返回 0：代理状态：已关闭（恢复原网络），没有“检查异常”行
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --check    # 只读：打印计划，应返回 0
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --install  # 改动本机：备份、替换、daemon-reload、验证
```

`--check` 在本机应列出（`<用户>` 是本机的 Linux 账号）：

```text
  替换  /usr/local/sbin/xq-proxyctl：2026-11-27 发布版 13d565953691… → 本目录版本 a744affb0ad6…（0755 root:root）
  替换  /etc/systemd/system/xq-proxy.service：2026-11-27 发布版 bb58a34dfd8f… → 本目录版本 0014f835a338…（0644 root:root）
  不变  /etc/systemd/system/xq-proxy-boot.service：已是本目录的版本（0644 root:root）
  替换  /home/<用户>/.config/xq/proxy.bash：2026-11-14、2026-11-15、2026-11-27 发布版 7497fe2cdac8… → 本目录版本 b581cc3edfde…（0644 <用户>）
systemd：xq-proxy.service 有变化，替换后核对并执行 systemctl daemon-reload
```

之后是 `状态文件：/var/lib/xq-proxy/state.json（只备份，不改动）` 和 `开关与残留：干净的 OFF（没有 ON 标记、防直连规则表、策略路由 18400–18402（IPv6 为 18402）的规则和本功能在 18388–18395 的规则、路由表 20260 的路由、xq-tun 和 conntrack zone 20262 中的连接）`，最后是 `检查通过，未改动任何东西。` 和 `--install` 的完整命令。除了 2026-11-27 那次的各项检查，它还核对新的核心单元带三项能力、各有一行以 `+` 执行的 `prepare` 和 `attach`，以及新版本保留的优先级上没有别人的规则。2026-11-27 修订的 OFF 也删除 zone `20262` 中本功能留下、没有 DNS 标记的连接（2026-11-14、2026-11-15 版只删带 DNS 标记的映射），所以不用等它们过期。

`--install` 与 2026-11-27 那次相同（备份到 `/var/backups/xq-proxy-before-upgrade-<UTC 时间>-<8 位随机十六进制>`，这次备份 `xq-proxyctl`、`xq-proxy.service`、`proxy.bash` 和 `state.json`），另在 `daemon-reload` 之后核对 systemd 加载的核心单元。输出依次是 `已替换 /usr/local/sbin/xq-proxyctl`、`已替换 /etc/systemd/system/xq-proxy.service`、`已替换 /home/<用户>/.config/xq/proxy.bash`、`已执行 systemctl daemon-reload`、`已核对：四个文件的 sha256、权限和属主与本目录版本一致`、`已核对：systemd 已加载新单元，启动复位仍启用，核心单元不自启`、`已核对：systemd 加载的 xq-proxy.service 给代理核心所需的能力，并以 root 执行 prepare 和 attach`、新控制器 `status` 的 OFF 输出、`已核对：status 退出码 0；仍是干净的 OFF` 和 `升级完成：代理保持 OFF，网络和服务没有改动。`。随后打印的下一步以 `下一步请在自己的终端执行（开启后 WSL 发往公网的流量经过 TUN，私网地址直连；依赖本机网络的会话会受影响）：` 开头；因为 `proxy.bash` 有新内容，第 1 步是 `新开一个 Bash 终端，或在本终端执行 source ~/.bashrc`，其余步骤顺延为第 2–6 步，最后是 `--rollback` 命令。

验收（改动本机）。先换上新函数：之前打开的终端（包括执行升级的这个）里仍是旧版 `xq_proxy*` 函数：

```bash
source ~/.bashrc                 # 或新开一个 Bash 终端
xq_proxystatus x; echo $?        # 应打印 用法：xq_proxystatus（不带参数），然后输出 2：已是新函数（这一步不调用控制器）
systemctl show xq-proxy.service --property=ExecStartPreEx,ExecStartPostEx,NeedDaemonReload
```

`systemctl show` 应有这三行（顺序可能不同，`…` 是运行信息）：

```text
ExecStartPreEx={ path=/usr/local/sbin/xq-proxyctl ; argv[]=/usr/local/sbin/xq-proxyctl prepare ; flags=privileged ; … }
ExecStartPostEx={ path=/usr/local/sbin/xq-proxyctl ; argv[]=/usr/local/sbin/xq-proxyctl attach ; flags=privileged ; … }
NeedDaemonReload=no
```

开启并检查：

```bash
xq_proxyon                                          # 应返回 0 并显示 公网出口 IP：<代理出口 IP>
xq_proxystatus                                      # 应返回 0，关键行见下
ss -H -l -n -t -u sport = :40                       # 应有 127.0.0.1:40 的 TCP LISTEN 和 UDP UNCONN
getent ahostsv4 ip.sb                               # DNS 仍经入口：应解析成功
curl --disable -4 --proxy '' --noproxy '*' --connect-timeout 5 --max-time 15 https://www.cloudflare.com/cdn-cgi/trace   # ip= 应为 <代理出口 IP>
systemctl show -p MainPID --value xq-proxy.service  # 记下核心 PID
xq_proxyon                                          # 重复 ON 不重启健康的核心
systemctl show -p MainPID --value xq-proxy.service  # 应与上面相同
```

`xq_proxystatus` 的关键行：

```text
代理状态：已开启（公网经代理；私网直连）
防直连：已开启
DNS 接管：应用 IPv4 TCP/UDP 53 → 127.0.0.1:40 → 代理 DoH；WSL 继续管理 resolver
配置检查：DNS 入口、接管规则、路由和运行版本正常
默认 DNS 连通性：成功（默认 DNS 10.255.255.254，example.com A）
```

本机预计没有 `提示：` 行：2026-11-28 用新控制器的代码只读核对，resolver 和私网范围都没有要提示的（IPv4 转发关闭，Windows 宿主 `172.21.32.1` 在私网范围内，`dummy0` 没有地址；这个 `dummy0` 在 2026-11-29 00:44 的虚拟机重启后消失）。

只读核对规则（ON 时）：

```bash
ip -4 rule show                                     # 18388–18395 和 18400–18402；18402 为 iif lo lookup 20260
ip -6 rule show                                     # 18388–18392 和 18402
sudo nft list table inet xq_proxy                   # 集合 lan_v4、lan_v6；四条链，没有 forward；output 链为上面的 20 条
sudo cat /run/xq-proxyctl/core.json                 # "loaded": true
systemctl show -p InvocationID --value xq-proxy.service   # 应等于 core.json 中的 "invocation"
```

私网直连（ON 时）：

```bash
ip -4 route get 1.1.1.1                             # 公网：dev xq-tun table 20260
ip -4 route get 172.21.32.1                         # Windows 宿主：dev eth0，不查表 20260
ip -4 route get 172.21.32.1 ipproto udp dport 53    # 发往私网的 DNS：dev xq-tun table 20260
sudo nft list chain inet xq_proxy output | grep -F 'skuid != 999'
ping -c 1 -W 2 172.21.32.1
sudo nft list chain inet xq_proxy output | grep -F 'skuid != 999'
```

`grep` 依次列出第 11、12、13 条。ping 之后第 11 条（`meta skuid != 999 ip daddr @lan_v4 counter … accept`）的计数应增加，第 13 条（`meta skuid != 999 counter … reject …`）不应增加。ping 有没有回应取决于 Windows 防火墙，没有回应不算失败。Windows 上有监听 WSL 一侧地址的其他服务时，也可以直接访问它来确认。

Windows 经 WSL IP 访问 WSL 内的服务（ON 时）。在 WSL 的一个终端启动临时服务（`Ctrl-C` 结束；`--directory` 指向一个空目录，以免把当前目录列给 Windows）：

```bash
python3 -m http.server 8000 --bind 0.0.0.0 --directory "$(mktemp -d)"
```

在另一个 WSL 终端记下末尾 reject 的计数，WSL IP 见 `xq_proxystatus` 的 `当前 WSL IP：` 一行：

```bash
sudo nft list chain inet xq_proxy output | grep reject | tail -n 1
```

在 **Windows PowerShell** 中执行（`<WSL IP>` 换成上面的地址；`localhost:8000` 走 WSL 的 localhost 转发，不能证明这一项）：

```powershell
curl.exe http://<WSL IP>:8000/
```

应返回目录列表的 HTML；之后再看一次末尾 reject，计数不应增加。

关闭：

```bash
xq_proxyoff                                         # 新函数：最后打印 直连出口 IP：…，查询失败时也返回 0
xq_proxystatus                                      # 应返回 0：已关闭，没有残留
```

然后按指南第 9 节的顺序重启（同 2026-11-28 上午那次）：先 `xq_proxyon`（从干净的 OFF 开启，核心 PID 会变）并确认 `xq_proxystatus` 返回 0，记下 `cat /proc/sys/kernel/random/boot_id`，再在 **Windows PowerShell** 执行 `wsl --list --verbose` 和 `wsl --terminate Ubuntu`。要同时验证新控制器下的虚拟机冷启动，可以改用 `wsl --shutdown`（会停止全部发行版）。重新进入后先不要 ON：

```bash
cat /proc/sys/kernel/random/boot_id             # 与停止前相同说明虚拟机没有重启
xq_proxystatus                                  # 应返回 0：已关闭
sudo journalctl -b -t xq-proxyctl --no-pager    # 应有 boot-off completed: … controller a744affb0ad6
sha256sum /usr/local/sbin/xq-proxyctl           # 应以 a744affb0ad6 开头
getent ahostsv4 ip.sb
curl --disable -4 --connect-timeout 5 --max-time 15 https://icanhazip.com   # 直连出口，不应是 <代理出口 IP>
```

`a744affb0ad6` 是新控制器 sha256 的前 12 位。虚拟机没有重启时，`-b` 也会列出升级前 2026-11-27 修订写的、带 `controller 13d565953691` 的记录（例如虚拟机启动时那条 `boot-off completed`），它们不算数。最后两行是指南第 9 节的 OFF 联网检查；之后再手动 ON，在新开的第二个终端里运行 `xq_proxystatus`（应返回 0）和 `getent ahostsv4 ip.sb`。ON 之后可以再看一次末尾 reject：按规则推断应保持不变，核心启动时 `xq-tun` 的那个 IPv6 包计在第 5 条。记录结果时不要写入公网出口 IP。

### 回滚

回滚把这次 `--install` 的备份放回原位，回到 2026-11-27 修订，同样只在干净的 OFF 下执行（改动本机）：

```bash
xq_proxyoff
xq_proxystatus    # 应返回 0：已关闭，没有残留
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --rollback /var/backups/xq-proxy-before-upgrade-<UTC 时间>-<随机>
```

备份目录以这次 `--install` 最后打印的命令为准（本机 2026-11-29 为 `/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9`），不是 2026-11-28 02:18 那次的 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252`：那次装上的文件已被替换，`--rollback` 拒绝覆盖升级之后又被改动过的文件。要一直回到 2026-11-14 版本，先回滚这次的备份，再回滚 02:18 那次的。`--rollback` 也放回 `proxy.bash`，之后新开终端或 `source ~/.bashrc` 才是旧函数。回滚后本机回到 2026-11-27 修订的行为：私网地址进入 TUN，有 `forward` 链，从 Windows 经 WSL IP 访问 WSL 内的服务失败，`attach` 写状态文件。IPv6 优先级 18400 或 18401 上有别人的规则时，回滚后旧版 ON 会拒绝，直到把它移走（新版和 `upgrade.py` 不再把这两个 IPv6 优先级当作本功能的）。`--rollback` 只在离线演练中用 2026-11-27 等版本的真实文件走过（退出 0），没有在宿主上执行过。

### 某一步失败时

| 步骤 | 处理 |
| --- | --- |
| `xq_proxyoff` | 状态显示 `OFF，但存在残留配置` 时，排除报错原因后再执行一次；回到干净的 OFF 之前不要继续 |
| `--check` 返回 1 | 没有改动任何东西。与 2026-11-27 那次相同的原因，按“2026-11-27 修订（2026-11-28 部署到本机）”的“某一步失败时”处理。新增的有：`IPv4 策略路由优先级 … 已被其他规则占用；新版本开启会拒绝（…）`（IPv6 同样）→ 新版本保留 18388–18395（IPv6 为 18388–18392），用 `ip -4 rule show` 找出那条规则的使用者，把它移到别的优先级后重跑，不要删除别人的规则；`新版本的 xq-proxy.service 没有以 root 执行新版控制器的 prepare 和 attach（…）` 或不让核心绑定 DNS 入口 → 工作树不是已审阅的版本，用 `git status` 和 `sha256sum -c SHA256SUMS` 核对 |
| `--install` 失败或被中断 | 自动按备份放回已替换的文件，与 2026-11-27 那次相同。原因是 `systemd 加载的 xq-proxy.service 不能按新版控制器的要求启动代理核心：…` 时，用 `systemctl cat xq-proxy.service` 查看是否有 drop-in 或别的改动 |
| 旧终端里的 `xq_proxyoff` 关闭成功却返回 1，显示 `公网出口 IP：获取失败…` | 那是旧函数。新开终端或 `source ~/.bashrc` |
| 升级后 `xq_proxyon` 被拒绝，报错以 `；未改变网络` 结尾 | 从干净的 OFF 开启时的预检，网络、ON 标记和状态都没有改动，不需要 OFF。原因含 `没有以特权（+）执行的 ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare` 或 `尚未重新载入（NeedDaemonReload=…）` 时，用上面的 `systemctl show` 和 `systemctl cat xq-proxy.service` 核对（单元文件或 drop-in 被改动过），只是 `NeedDaemonReload=yes` 时执行 `sudo systemctl daemon-reload` 后重试；其余原因同 2026-11-27 那次，或回滚 |
| `xq_proxyon` 报 `systemctl restart xq-proxy.service 已返回，但…；guard 保留` | 核心的这次启动没有被 `attach` 确认（没有启动记录、没有确认或记录不可读）。防直连规则保留，不会回落直连；看 `sudo journalctl -u xq-proxy.service -n 80 --no-pager` 中 `prepare`、`attach` 的报错，处理后再执行 `xq_proxyon`，或执行 `xq_proxyoff` |
| ON 之后 `xq_proxystatus` 返回 1 | 防直连规则保留；按 `检查异常：` 逐项处理（`上一次 xq_proxyon 没有完成；核心随后已启动并附加路由…` 时再执行一次 `xq_proxyon`），或执行 `xq_proxyoff` 回到普通网络，再决定是否回滚 |
| 私网直连的检查不符（`ip -4 route get 172.21.32.1` 显示 `dev xq-tun`，或 ping 之后第 13 条的计数增加） | 内核里的规则不是 2026-11-28 修订的：看 `xq_proxystatus` 的 `检查异常：` 和 `ip -4 rule show`，记下输出；执行 `xq_proxyoff` 后再决定是否回滚 |
| Windows 上的 `curl.exe` 没有回应 | 先在 OFF 下做同样的测试：OFF 时也不通，问题在 Windows 一侧（防火墙等）；只在 ON 时不通，看末尾 reject、第 13 条的计数和 `提示：` 行，记下输出 |
| 报 `xq-proxy: 当前不在宿主（PID 1）的网络命名空间中：…；拒绝执行`，journal 有 `controller refused: …` | 控制器在别的网络命名空间里（例如 `unshare --net`、容器中）被运行，什么都没改；在发行版自己的终端执行 |
| 重启后不是 OFF，或 journal 中没有带 `a744affb0ad6` 的 `boot-off completed` | `sudo journalctl -b -u xq-proxy-boot.service --no-pager` 查看启动复位；需要普通网络时执行 `xq_proxyoff`（函数未加载时用 `sudo /usr/local/sbin/xq-proxyctl off`） |
| `--rollback` 返回 1 | 与 2026-11-27 那次相同：校验不过、文件在升级后又被改动、不是干净的 OFF 时拒绝，什么都没改，按列出的原因处理 |

## 2026-11-29 部署与验收

2026-11-29（America/Los_Angeles）本机按上面的“部署与验收步骤（2026-11-29 已执行）”从 2026-11-27 修订升级到 2026-11-28 修订。改动本机的命令（OFF、`upgrade.py --install`、ON、虚拟机重启）和 Windows 一侧的测试都由用户在自己的终端执行；文件、规则、单元、核心启动记录、计数和路由查询由 Claude Code 只读核对（另以普通账号发了一个 ping），没有借此改动规则、路由、服务或已安装文件。重启之后的 OFF 联网检查和第二终端检查没有做，见下面的“没有做或没有观察到的”。代理出口与以前相同，记为 `<代理出口 IP>`；直连出口不记录。

### 升级（upgrade.py）

| 时间 | 用户执行 | 结果 |
| --- | --- | --- |
| 约 00:32:54 | `xq_proxyoff && xq_proxystatus`（2026-11-27 修订的控制器和旧函数） | journal `off completed: owned DNS mappings, routes and guard removed; controller 13d565953691`；`xq_proxystatus` 为 OFF，没有残留。旧函数把直连出口打印在旧标签 `公网出口 IP：` 下 |
| 随后 | `sudo python3 -I …/upgrade.py --check` | 通过，见下 |
| 00:33:05 | `sudo python3 -I …/upgrade.py --install` | 备份、替换、`daemon-reload`、核对，见下 |
| 00:33:16–17 | `source ~/.bashrc`，然后 `xq_proxyon`（新控制器，从干净的 OFF 开启） | 见下面的“第一次 ON” |

`--check` 把四个源文件都认作 2026-11-28 发布版（启动复位单元为 2026-11-14、2026-11-15、2026-11-27、2026-11-28 发布版），列出的计划与“`--check` 在本机应列出”相同：替换 `xq-proxyctl`（2026-11-27 发布版 `13d565953691…` → `a744affb0ad6…`，0755 root:root）和 `xq-proxy.service`（`bb58a34dfd8f…` → `0014f835a338…`，0644 root:root），启动复位单元不变，替换 `proxy.bash`（2026-11-14、2026-11-15、2026-11-27 发布版 `7497fe2cdac8…` → `b581cc3edfde…`，0644 `<用户>`），以及 `systemd：xq-proxy.service 有变化，替换后核对并执行 systemctl daemon-reload`。残留一行与预计的一字不差：`开关与残留：干净的 OFF（没有 ON 标记、防直连规则表、策略路由 18400–18402（IPv6 为 18402）的规则和本功能在 18388–18395 的规则、路由表 20260 的路由、xq-tun 和 conntrack zone 20262 中的连接）`。最后是 `检查通过，未改动任何东西。`。

`--install`：

- 备份到 `/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9`（08:33:05 UTC，即本地 00:33:05）。
- 输出与“部署与验收步骤（2026-11-29 已执行）”中的预计逐行相同：三行 `已替换`、`已执行 systemctl daemon-reload`、`已核对：四个文件的 sha256、权限和属主与本目录版本一致`、`已核对：systemd 已加载新单元，启动复位仍启用，核心单元不自启`、`已核对：systemd 加载的 xq-proxy.service 给代理核心所需的能力，并以 root 执行 prepare 和 attach`、新控制器 `status` 的 OFF 输出、`已核对：status 退出码 0；仍是干净的 OFF` 和 `升级完成：代理保持 OFF，网络和服务没有改动。`。
- 随后打印的下一步以第 1 步 `新开一个 Bash 终端，或在本终端执行 source ~/.bashrc` 开始，然后是第 2–6 步和这个备份的 `--rollback` 命令。

### 第一次 ON（00:33:16–17）

`source ~/.bashrc` 之后执行 `xq_proxyon`，从干净的 OFF 开启：journal 00:33:16 `attach completed: TUN routes and local DNS TCP/UDP 40 ready; resolver unchanged`，00:33:17 `on completed: configuration and default DNS healthy; controller a744affb0ad6`。输出的关键行：

```text
代理状态：已开启（公网经代理；私网直连）
防直连：已开启
DNS 接管：应用 IPv4 TCP/UDP 53 → 127.0.0.1:40 → 代理 DoH；WSL 继续管理 resolver
配置检查：DNS 入口、接管规则、路由和运行版本正常
默认 DNS 连通性：成功（默认 DNS 10.255.255.254，example.com A）
公网出口 IP：<代理出口 IP>
```

前五行与“`xq_proxystatus` 的关键行”的预计相同，没有 `提示：` 行。

### 部署后只读核对（00:34:49–00:40）

| 项目 | 结果 |
| --- | --- |
| 已安装文件 | sha256：`/usr/local/sbin/xq-proxyctl` `a744affb0ad6…`、`xq-proxy.service` `0014f835a338…`、`xq-proxy-boot.service` `5c71563b0b72…`、`~/.config/xq/proxy.bash` `b581cc3edfde…`，都与仓库相同 |
| 策略规则 | IPv4：18388 `iif lo ipproto udp dport 53 lookup 20260`，18389 同样的 tcp 规则，18390–18395 `to <范围> iif lo lookup main`（`ip` 把最后一条显示为 `to 255.255.255.255`，不带 `/32`），18400 `iif xq-tun lookup main`，18401 `uidrange 999-999 lookup main`，18402 `iif lo lookup 20260`；IPv6：18388、18389 `… unreachable`，18390–18392，18402 `iif lo lookup 20260`。与“策略规则与防直连规则”的表一致 |
| 核心单元 | `ActiveState=active`、`SubState=running`、`NeedDaemonReload=no`；`ExecStartPreEx` 显示 `argv[]=/usr/local/sbin/xq-proxyctl prepare ; flags=privileged`，`ExecStartPostEx` 显示 `… attach ; flags=privileged` |
| 核心启动记录 | 单元的 `InvocationID` 等于 `core.json` 的 `invocation`，`"loaded": true`；`/run/xq-proxyctl` 为 0700 root:root，`core.json` 为 0600 root:root |
| 状态文件 | `state.json` 的 `phase` 为 `active`，没有 `running_*` 键（配置和二进制的摘要改记在 `core.json`，`attach` 不再写 `state.json`） |
| 防直连规则 | 四条链（`dns_zone_output`、`core_mark`、`dns_nat_output`、`output`）和两个集合，没有 `forward` 链，`output` 链 20 条 |
| 路由查询（不发包） | `ip -4 route get 1.1.1.1` → `dev xq-tun table 20260`；`172.21.32.1` → `dev eth0`；`172.21.32.1 ipproto udp dport 53` → `dev xq-tun table 20260`；`192.168.1.1` → `via 172.21.32.1 dev eth0` |
| 私网直连 | 以普通账号执行一次 `ping -c 1 -W 2 172.21.32.1`，有回应（0.3 ms）；第 11 条（核心以外发往私网 IPv4，accept）从 0 变为 1 个包、84 字节，第 13 条和末尾 reject 保持 0 |

ON 之后约 1.5 分钟，`output` 链的计数：

- 第 5 条（进入 `xq-tun` 的 IPv6，drop）：1 个包、48 字节，即核心建 TUN 时它的路由器请求（RS）；2026-11-27 修订下这个包计入末尾 reject。
- 第 2、13、14 条和末尾 reject：0。
- 第 18 条（没有 socket、发往私网的 IPv4）：15 个包，每个 40 字节，正是不带选项的 TCP RST 的大小。可能是对 Karing 迟到的包的回应，那些连接属于被 OFF 停掉的旧核心；这是推断，没有抓包。这个修订之前，这类包落到末尾 reject。

### 验收（00:40–00:46）

| 项目 | 时间 | 结果 |
| --- | --- | --- |
| 重复 ON | 00:40 之后 | `systemctl show -p MainPID --value xq-proxy.service` 在 `xq_proxyon` 前后都是 432854：健康的核心没有重启。通过 |
| Windows 经 WSL IP 访问 WSL 内的服务（ON） | 00:42:36 | 服务器记录了来自 Windows 宿主的 `GET / … 200`，见下。通过 |
| OFF（新函数） | 随后 | `xq_proxyoff` 最后一行是 `直连出口 IP：…`（不记录），`echo $?` 输出 0；`xq_proxystatus` 为 OFF，没有残留。通过 |
| 再次 ON（从干净的 OFF） | 随后 | 健康；`xq_proxystatus` 健康 |
| ON 标记在时重启虚拟机 | 00:44 | `boot-off` 复位为 OFF，见下。通过 |
| 重启后 ON | 00:45:51–52 | journal `attach completed` 00:45:51，`on completed` 00:45:52（`controller a744affb0ad6`）；关键行与第一次 ON 相同，包括 `公网出口 IP：<代理出口 IP>`。通过 |

Windows 经 WSL IP 访问：WSL 中运行 `python3 -m http.server 8000 --bind 172.21.38.15 --directory "$(mktemp -d)"`（`172.21.38.15` 是 `status` 显示的 WSL IP）；用户在 Windows PowerShell 中用 `curl.exe` 访问，服务器记录 `172.21.32.1 - - [29/Nov/2026 00:42:36] "GET / HTTP/1.1" 200 -`，之后用 `Ctrl-C` 停止。Claude Code 先试过经 WSL 互操作调用 Windows 的 `curl.exe` 自己做这项测试，失败（`UtilAcceptVsock … accept4 failed 110`）：它的 shell 运行在 VS Code 的远程服务器下，互操作走 vsock 而不是 IP，与代理无关；所以改由用户执行。

虚拟机重启：

- 重启前是 ON，ON 标记在。
- 内核启动时间为 00:44:42（`uptime -s`），即虚拟机冷启动；之前留在宿主上的 `dummy0` 随之消失。
- 这次启动的 journal：00:44:37 `boot-off completed: owned DNS mappings, routes and guard removed; controller a744affb0ad6`（刚启动时 journal 的时间戳可能比 `uptime -s` 早几秒），随后是 OFF 的状态输出；`journalctl -b -t xq-proxyctl` 没有更早的记录（虚拟机重启过，不像 2026-11-28 03:18 那次还列出旧控制器的记录）。重新进入后 `xq_proxystatus` 为 OFF。
- 所以 ON 标记在时的虚拟机冷启动在 2026-11-28 修订的控制器下也观察到了（2026-11-27 修订下是 2026-11-28 16:26:32 那次，见“2026-11-28 下午：冷启动观察与 Gemini 审查”）。

重启后由 Claude Code 只读核对（00:47:49）：

- `status` 退出 0；核心 active，`NeedDaemonReload=no`；`InvocationID` `9df85233…` 等于 `core.json` 的记录，`loaded` 为 true。
- 00:45:51 的 ON 以来的计数：第 5 条 1 个包、48 字节（`xq-tun` 的 RS）；第 19 条（没有 socket、发往私网的 IPv6）1 个包、56 字节，是冷启动之后 `eth0` 的路由器请求，现在被放行，不再像 2026-11-28 下午那样计入末尾 reject；第 18 条 2 个包、80 字节；第 11–14 条和末尾 reject 都是 0。
- `eth0` 的 `/proc/net/dev_snmp6`：`Icmp6OutRouterSolicits` 6、`Ip6OutRequests` 15、`Icmp6OutMLDv2Reports` 7。

### 没有做或没有观察到的

- 重启之后没有做指南第 9 节的 OFF 联网检查（`getent`、直连 `curl`）和第二终端检查，也没有记下 `boot_id`（内核启动时间已说明虚拟机重启过）。重启之前，新函数 OFF 的直连出口查询成功，说明 OFF 时直连正常。
- 与“部署与验收步骤（2026-11-29 已执行）”的其他出入：`xq_proxystatus x`、`ss … sport = :40`、ON 时的 `getent ahostsv4 ip.sb` 和经代理的 `curl` 出口检查没有记录结果（ON 的输出显示了 `<代理出口 IP>`）；规则、单元、计数、路由查询和 ping 由 Claude Code 核对；Windows 测试的服务绑定 WSL IP，而不是 `0.0.0.0`；测试前后末尾 reject 的计数没有记下（随后的 OFF 删除了规则表）。
- 宿主上没有观察到、只由测试覆盖：Docker（本机没有安装）；旧形式 18402 的替换（这次从干净的 OFF 升级）；一次失败的 ON 之后由 systemd 自动重启核心（`status` 的 `上一次 xq_proxyon 没有完成；…`）；防直连规则表被清空；IPv4 转发开启。从源端口 53 连接本机的对端同样没有观察到，它只按代码推断，没有测试（见上面“2026-11-28 修订（2026-11-29 部署到本机）”的“已知限制”）。“2026-11-28 部署与验收”的“仍未在宿主上观察到的”中，源端口 40 回包身份的 drop 和最后一条列出的只由测试覆盖的各项，这次也没有观察到。

### 备份与回滚

备份 `/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9` 中是被替换的 2026-11-27 修订文件（`xq-proxyctl` `13d565953691…`、`xq-proxy.service` `bb58a34dfd8f…`、`proxy.bash` `7497fe2cdac8…`）和升级时的 `state.json`（按 `upgrade.py` 的做法；目录内容没有记录）。回到 2026-11-27 修订的回滚只在干净的 OFF 下执行（改动本机；`--install` 最后打印的也是这个备份的 `--rollback` 命令），没有执行过：

```bash
xq_proxyoff
xq_proxystatus    # 应返回 0：已关闭，没有残留
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --rollback /var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9
```

回滚之后的情况见“2026-11-28 修订（2026-11-29 部署到本机）”的“回滚”。要回到 2026-11-14 版本，先回滚这个备份，再回滚 2026-11-28 的 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252`。确定不再回滚之前，保留这两个备份目录，也不要删改仓库中的 `upgrade.py`。

## 2026-11-28 下午：冷启动观察与 Gemini 审查

本节是本机运行的 2026-11-27 修订（`13d565953691…`）下的记录。改动本机的命令（`xq_proxyon`）由用户执行，其余是只读核对。公网出口 IP 不记录。

### 两次虚拟机冷启动

- 虚拟机在 16:26:32 和 16:27:09 冷启动了两次，第一次只运行了约 28 秒。之前留在宿主上的 `dummy0` 随之消失。
- 两次 `boot-off` 都由 2026-11-27 修订的控制器执行（完成日志带 `controller 13d565953691`），都正常完成。
- 第一次冷启动之前，最后一个事件是 03:20:15 的 ON，所以启动时 ON 标记还在：第一次 `boot-off` 走的正是此前没有观察到的路径，即新控制器下的虚拟机冷启动，内核里没有残留，只有磁盘上的 ON 标记（见“2026-11-28 部署与验收”的“仍未在宿主上观察到的”）。
- 16:28:21 用户执行 `xq_proxyon`，核心随之启动；之后只读的状态检查健康，退出 0。核对会话中更早的一次退出 1 来自没有 TTY 的 sudo，与代理无关。
- `dummy0` 之后又出现了：一次验证中，无特权网络命名空间里的实验自动加载了 dummy 模块，模块初始化时在宿主（初始）网络命名空间里建出 `dummy0`。它是 DOWN，没有地址，也没有路由；下一次虚拟机重启时消失，也可以由用户在自己的终端执行 `sudo ip link del dummy0` 删除。（2026-11-29 注：它在 00:44 的虚拟机重启后消失，见“2026-11-29 部署与验收”。）

### `eth0` 的路由器请求计入末尾 reject

- 到 16:32，`output` 链的末尾 reject 计了 3 个包、160 字节：1 个是核心建 TUN 时 `xq-tun` 的路由器请求（RS，48 字节，与上午核对过的两次核心启动相同）；2 个是 `eth0` 发出的 56 字节的包。
- `eth0` 自己的计数：请求发送的 RS 16 个，实际发出 14 个，少的 2 个就是这两个包。56 字节正是带源链路层地址选项的 RS 的大小。这是按计数推断的，没有抓包。
- 原因：冷启动之后 `eth0` 按指数退避发送 RS，间隔从 4 秒起倍增，最长 3600 秒；ON 之后发出的被拒绝。内核控制 socket（NDISC、MLD）发出的包没有带文件的 socket，所有 `meta skuid` 测试对它们都不成立，于是落到末尾 reject。此后约 2 小时内大约还有 4–5 个，再往后每小时 1 个。
- 不是泄漏：它们是链路本地的组播包，在本机被拒绝。
- 上午 617 秒的计数（见“2026-11-28 部署与验收”的“实测：防直连计数”）没有看到这类包：那时虚拟机已经运行了很久，间隔早已是每小时一次。
- 2026-11-28 修订放行没有 socket 的、发往私网 IPv6 的包（第 19 条），并单独丢弃进入 `xq-tun` 的 IPv6（第 5 条），末尾 reject 只计真正的异常，见“2026-11-28 修订（2026-11-29 部署到本机）”。（2026-11-29 注：部署之后那次冷启动中，`eth0` 的 RS 计入第 19 条，`xq-tun` 的 RS 计入第 5 条，末尾 reject 为 0，见“2026-11-29 部署与验收”。）

### Gemini 对 2026-11-27 修订的审查

Gemini 审查了本机部署的 2026-11-27 修订，提出 15 条意见（按问题编号，编号 1、7、8、10 下各有两到三条），由 Claude Code 逐条核实（读代码、离线复现，必要时在隔离命名空间中实验）。没有一条是高严重度，也没有一条能让流量直接绕过代理：最坏的后果都是失败关闭（不能联网，或 `status` 报告问题）。Gemini 总体高估了影响。完全属实 2 条（都是低），不成立 1 条，其余部分属实。

| 编号 | 意见 | 核实结论 | 严重度 | 要点 | 2026-11-28 修订的处理 |
| --- | --- | --- | --- | --- | --- |
| 1 | `attach` 不持锁就写整个 `state.json` | 部分属实 | 低 | 竞态存在，离线复现过，但窗口很窄；`status` 会报告问题，下一次 ON 修复 | C1：核心启动记录；`attach` 不再写 `state.json` |
| 1 | 配置和二进制的摘要在核心启动之后才计算 | 部分属实 | 低 | 只有持锁的 ON 写配置；剩下的只有“核心启动的那一刻有人手动升级 sing-box” | C1：摘要由 `ExecStartPre=+` 的 `prepare` 在核心启动之前记下，绑定 `INVOCATION_ID` |
| 2 | 没有网络命名空间检查 | 部分属实 | 中 | 机制如其所说，但宿主仍失败关闭，`status` 列出残留；不是泄漏 | C2：控制器的每个命令和 `install.py` 在非宿主网络命名空间、或 PID 1 不是 systemd 时拒绝 |
| 3 | `upgrade.py` 不检查核心单元的能力 | 部分属实 | 低 | 属实，但发布前的离线测试能发现；只影响以后的修订 | C3：`upgrade.py` 检查源单元和已加载单元的能力 |
| 4 | 容器的 DNS 绕过防直连规则 | 部分属实 | 中 | 在已部署的修订中，查询经 WSL DNS 到达 Windows（名称外泄），但回答回不来，所以容器 DNS 只是失败；本机没有容器 | 改为设计行为：TUN 不接管 Docker，容器 DNS 直接用 WSL 的 resolver（写入文档） |
| 5 | 私网目的地被送进代理 | 部分属实 | 低 | 不是绕过，而是交给了 Karing；是否到达远端节点取决于 Karing | 改为私网直连（用户的决定） |
| 6 | 不了解 NSS 和 resolved | 部分属实 | 低 | 本机和指南要求的配置不受影响 | 只写入文档 |
| 7 | `managed_dns` 只做字符串匹配 | 部分属实 | 低 | 这是记录在案的设计；WSL 生成的 resolv.conf 从不含那些写法 | 只写入文档 |
| 7 | 广播地址的 nameserver 能通过预检 | 部分属实 | 低 | 要到改动网络之后才会失败，但 WSL 从不生成这样的文件 | 只写入文档 |
| 7 | 带 `%scope` 的条目使计数出错 | 不成立 | — | glibc 2.39 保留这些条目（在隔离命名空间中测试过） | — |
| 8 | `xq_proxyoff` 的退出码 | 属实 | 低 | 关闭成功之后，出口 IP 查询失败时返回 1（最长可能挂起 16 秒） | C8：关闭成功后返回 0 |
| 8 | `xq_proxystatus` 的参数 | 部分属实 | 低 | 参数被静默忽略；它所说的 journal 错误不会出现 | C8：拒绝参数，返回 2 |
| 9 | 没有核心连接标记的冲突预检 | 部分属实 | 低 | 代码已拒绝原生 nft 的冲突；建议的 conntrack 检查帮助不大，还会误报 | 只写入文档 |
| 10 | `atomic()` 不对父目录 fsync | 属实 | 低 | 丢数据要等虚拟机崩溃，那时内核状态也没了，由 `boot-off` 处理 | C10a：对父目录 fsync |
| 10 | 一条残留的映射就让 ON 走修复路径 | 部分属实 | 低 | 记录在案的设计；正常使用中不会发生 | 只写入文档（C10b） |

Gemini 对第 4 条的建议（加一条 input 链丢弃这类查询）没有采纳：它与“TUN 不接管 Docker”的用户决定冲突，还会让容器 DNS 永远失败。

## 2026-11-27 修订（2026-11-28 部署到本机）

仓库 `WSL_TUN/scripts/xq-proxy/` 在 2026-11-27 到 2026-11-28 晚是 2026-11-27 修订（之后是 2026-11-28 修订，2026-11-29 部署到本机，见“2026-11-28 修订（2026-11-29 部署到本机）”）。它保留 2026-11-15 修订（从未部署）的两处变化，移植了 VPS 用户级方案 `xq-user-tun` 的几项防护，并修复了“2026-11-27 只读核对”和四轮独立审查发现的问题。2026-11-28 02:18:37 用 `upgrade.py --install` 部署到本机，02:18:44 第一次 ON，03:17–03:23 完成验收；在此之前没有在任何宿主上执行过 ON/OFF。经过和结果见“2026-11-28 部署与验收”。

| 受管文件 | 2026-11-14 版本（本机运行到 2026-11-28 02:18；2026-11-15、2026-11-27 只读核对未变） | 2026-11-27 修订（2026-11-28 02:18:37 到 2026-11-29 00:33 本机运行，部署后核对一致） |
| --- | --- | --- |
| `xq-proxyctl` → `/usr/local/sbin/xq-proxyctl` | `6bf4c30a0fd4e5bb42d519aa7ddf586a09ebd1fe2ed65eec55d8b6a136880708` | `13d565953691edf55f28845e2d86b415f7b9db5cfc37bc9631aa9bfadeb6be5e` |
| `xq-proxy.service` | `c1d5352ada541ee0eccfbe8381181e83c451b5f3cf44c3788ceb0573ce412a37` | `bb58a34dfd8f4df94b5624baf4b4ef5ace20f92ff71964f5de992a404a3b97e0`（新增 `CAP_NET_BIND_SERVICE`） |
| `xq-proxy-boot.service` | `5c71563b0b722546bc3995f06f345c02d6d311565233ed39368d97e1be3560e4` | 不变 |
| `proxy.bash` → `~/.config/xq/proxy.bash` | `7497fe2cdac850694e68e4b23867b87223638bf9c46433db33c58f6ba5928799` | 不变 |

新增的升级工具 [upgrade.py](../WSL_TUN/scripts/xq-proxy/upgrade.py)、修改后的 `install.py` 和各测试文件的校验值见 [SHA256SUMS](../WSL_TUN/SHA256SUMS)（`SHA256SUMS` 随仓库更新，现在列的是 2026-11-28 修订的文件；2026-11-27 修订各文件的校验值见提交 `588fda1` 中的 `SHA256SUMS`）。机制细节和完整的已知限制见 [脚本说明](../WSL_TUN/scripts/xq-proxy/README.md)。

### 与 2026-11-14 版本的差异

| 项目 | 2026-11-14 版本（升级前） | 2026-11-27 修订（2026-11-28 到 2026-11-29 本机运行） |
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
- ON 期间从 Windows 经 WSL IP 直接访问 WSL 内的服务会失败（回包按策略路由进 TUN），localhost 转发不受影响。这是按路由查询推断的，未实测；2026-11-14 版本相同。2026-11-28 修订放行这类回包，2026-11-29 部署后实测可以访问，见“2026-11-28 修订（2026-11-29 部署到本机）”和“2026-11-29 部署与验收”。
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

- 新控制器下的虚拟机冷启动：这次重启保留了虚拟机。ON 之后冷启动是更简单的路径（内核里没有残留，只有磁盘上的 ON 标记），2026-11-14 控制器下观察过三次。（2026-11-28 注：同日 16:26:32 已观察到，之后 16:27:09 又冷启动一次，见“2026-11-28 下午：冷启动观察与 Gemini 审查”。）
- `eth0` 自己的 IPv6 RS、MLD 计入末尾 reject（按规则推断会偶尔发生）。（2026-11-28 注：下午冷启动之后，到 16:32 按计数推断计入了 2 个 RS，见同一节。）
- 源端口 40 回包身份的 drop 真正拦下别人的应答。
- ON 期间从 Windows 经 WSL IP 访问 WSL 内的服务（已知限制，按路由推断）。（2026-11-28 注：2026-11-28 修订放行这类回包，部署后按“2026-11-28 修订（2026-11-29 部署到本机）”的验收步骤检查。2026-11-29 注：已检查，从 Windows 经 WSL IP 的请求得到 200，见“2026-11-29 部署与验收”。）
- 下面这些只由离线或隔离测试覆盖，没有在宿主上走过：干净 OFF 下的预检失败、修复式开启、从 ON 状态升级时的入口迁移、`boot-off` 在系统已运行时拒绝（不要在宿主上演练）、规则集被清空后的行为、核心连接标记的 UDP 和 ICMP 放行、普通用户运行控制器时的一行提示、`--rollback` 以及回滚后旧控制器读取新状态文件。

### 备份与回滚

备份 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252` 中是 2026-11-14 版的 `xq-proxyctl`（`6bf4c30a…`）和 `xq-proxy.service`（`c1d5352a…`）、升级时的 `state.json`、`manifest.json` 和 `upgrade.log`。回滚只在干净的 OFF 下执行（改动本机；`XQ_WSL_TUN` 按上文设置，`--install` 最后打印的是同一条命令的绝对路径形式）：

```bash
xq_proxyoff
xq_proxystatus    # 应返回 0：已关闭，没有残留
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --rollback /var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252
```

它放回 `6bf4c30a…` 和 `c1d5352a…` 并执行 `daemon-reload`，`state.json` 保持现状；它把自己的输出写成备份目录中的 `upgrade.log`，覆盖安装时的记录，需要保留时先复制出来。回滚依赖仓库中的 `upgrade.py`：确定不再回滚之前，保留这个备份目录，也不要删改仓库中的 `upgrade.py`。回滚之后的情况见上面的“回滚”。

> 2026-11-28 注：仓库中的 `upgrade.py` 已随 2026-11-28 修订改动；按代码，`--rollback` 的流程和备份格式（`xq-proxy-upgrade-backup/1`）没有变。部署 2026-11-28 修订之后（2026-11-29 已部署，那次新建的备份是 `/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9`），要先用那次新建的备份回滚到 2026-11-27 修订，才能再用这个备份回到 2026-11-14 版本：`--rollback` 拒绝覆盖升级之后又被改动过的文件，顺序反了时什么都不改。见“2026-11-28 修订（2026-11-29 部署到本机）”的“回滚”。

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

> 2026-11-28 注：2026-11-28 修订的 `tests/netns-check.py` 不再建 dummy 设备，只建 veth 对、网桥和 TUN，并且在这三种驱动既没有内建也没有加载时拒绝运行，不会再这样在宿主留下 `dummy0`。宿主上现在的 `dummy0` 来自另一次实验，见“2026-11-28 下午：冷启动观察与 Gemini 审查”。（2026-11-29 注：它在 00:44 的虚拟机重启后消失。）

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
| 去掉所有应用层代理变量，并使用 curl 的 `--proxy '' --noproxy '*'` | 在 TUN 和 guard 已启用的条件下，出口仍为 `<代理出口 IP>`，识别为 US |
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

用户反馈新终端 DNS 失败时，日志显示仍是部署前已启动的同一次 WSL 运行，且 TUN 仍处于此前保留的 ON。随后实际执行 OFF，确认 `ip.sb`、`baidu.com` DNS 正常，`http://ip.sb`、`https://www.baidu.com`、`https://icanhazip.com` 返回 HTTP 200，直连出口 `<直连出口 IP>`；TUN 设备消失，自有策略路由清除。那次处理后保持 OFF；后续用户又手动开启并完成了 [ON 审查](../WSL_TUN/2026-11-13-ON状态复查.md)。以上为用户要求的普通 OFF 联网验收，不是绕过 ON 保护的测试。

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

验证结果：29 项离线回归测试通过；受保护的实际测试确认错误 DNS 和缺失规则返回异常、损坏的 DNS 备份可安全恢复、无标记/guard 的 DNS 残留可由 OFF 清理、再次 ON 不会误保存残留 DNS。验收结束保持 ON，HTTPS 出口 `<代理出口 IP>`，地区 US。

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

> 2026-11-29 起本机运行 2026-11-28 修订，本节的几处随之改变：`status` 首行为 `代理状态：已开启（公网经代理；私网直连）`，另按核心启动记录 `/run/xq-proxyctl/core.json` 判断核心、核对核心单元的 `prepare` 和 `attach`，严格的 rp_filter 只在 Windows 宿主不在私网范围时报告；nft 表有 `lan_v4`、`lan_v6` 两个集合和 `dns_zone_output`、`core_mark`、`dns_nat_output`、`output` 四条链，没有 `forward` 链；`ip -4 rule show` 另有 18388–18395，`ip -6 rule show` 另有 18388–18392，18402 带 `iif lo`；完成事件末尾为 `controller a744affb0ad6`。2026-11-29 本机看到的首行、集合和链、策略规则和完成事件都是如此，见“2026-11-29 部署与验收”；上文的 `代理状态：已开启（WSL 全流量）` 和五条链是 2026-11-27 修订的。差异见“2026-11-28 修订（2026-11-29 部署到本机）”。

核心未工作时先看日志：

```bash
journalctl -u xq-proxy.service -n 80 --no-pager
journalctl -u xq-proxy-boot.service -n 80 --no-pager
journalctl -t xq-proxyctl -n 80 --no-pager
```

`xq-proxyctl` 标签记录控制器启停结果、默认 DNS 探测失败和控制器异常；ON、OFF 和 `boot-off` 的完成事件末尾带 `controller <控制器 sha256 的前 12 位>`（本机 2026-11-29 起为 `a744affb0ad6`，此前的 2026-11-27 修订为 `13d565953691`），用来确认记录来自哪一版控制器；`upgrade.py` 的事件记在 `xq-proxy-upgrade` 标签下。核心的连接错误仍查看 `xq-proxy.service`。日志不可读时使用 `sudo journalctl`。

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
/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9/
/var/backups/xq-proxy-before-upgrade-20261211T151600Z-aa47182a/
```

前两项是初次部署前的系统与 `.bashrc` 备份；中间三项依次是改为启动默认 OFF、状态检查与 DNS 恢复改进、2026-11-14 DNS 接管修复之前的备份；倒数第三项是 2026-11-28 `upgrade.py --install` 的备份（2026-11-14 版本的 `xq-proxyctl`、`xq-proxy.service` 和当时的 `state.json`，以及 `manifest.json`、`upgrade.log`；目录 0700、文件 0600，均属 root），回到 2026-11-14 版本时在回滚后两项之后用它，见“2026-11-28 部署与验收”；倒数第二项是 2026-11-29 `upgrade.py --install` 的备份（2026-11-27 修订的 `xq-proxyctl`、`xq-proxy.service`、`proxy.bash` 和当时的 `state.json`），回到 2026-11-27 修订时在回滚最后一项之后用它，见“2026-11-29 部署与验收”；最后一项是 2026-12-11 `upgrade.py --install` 的备份（2026-11-28 修订的 `xq-proxyctl`、`xq-proxy.service`、`proxy.bash` 和当时的 `state.json`），回到 2026-11-28 修订用它，见“2026-12-11 原机器升级到修订 F 与验收”。`upgrade.py --list` 把三个 `xq-proxy-before-upgrade-…` 列为升级备份；`xq-proxy-before-deploy-…`、`xq-proxy-before-default-off-…` 和 `xq-proxy-before-dns-reliability-…` 三项早于 `install.py` 和 `upgrade.py`，不是这两个工具建立的，被列为“未知 xq-proxy 条目”（无法核验），`--list` 因此返回 1。

可复现文件以 [WSL_TUN/scripts/xq-proxy](../WSL_TUN/scripts/xq-proxy/README.md) 为准，其中首次安装器 `install.py` 按 [从零复现指南](../WSL_TUN/WSL-从零复现指南.md) 使用；[VPS_TUN/scripts/xq-proxy](../VPS_TUN/scripts/xq-proxy/README.md) 保留 WSL 控制器的副本、DNS 修复说明和隔离测试（副本的版本见该目录说明；安装和升级以 WSL_TUN 为准）。2026-11-14 修订以现场较新的控制器为基线，同步 DNS 恢复校验、状态检查和 boot-off 策略，再增加本地 DNS 接管；当时归档控制器与现场一致（“2026-11-14 故障与修复验收”中的 SHA256）。2026-11-15 至 2026-11-28 归档控制器比现场新（先是未部署的 2026-11-15 修订，后是 2026-11-27 修订）；2026-11-28 现场升级到 2026-11-27 修订后，归档（WSL_TUN 和 VPS_TUN 的副本）与现场再次一致，校验值见“2026-11-27 修订（2026-11-28 部署到本机）”。2026-11-28 晚到 2026-11-29 00:33 归档又比现场新（仓库是当时待部署的 2026-11-28 修订）；2026-11-29 现场升级到 2026-11-28 修订后，归档与现场再次一致，校验值见“2026-11-28 修订（2026-11-29 部署到本机）”。2026-12-04 起归档又比本机的现场新（修订 A 至 F，先部署在 `workpcchris`）；2026-12-11 本机升级到修订 F 后，归档与现场再次一致，校验值见“2026-12-11 原机器升级到修订 F 与验收”。已经装过本方案的机器用 `upgrade.py` 原地升级，不要再次运行 `install.py`；升级前的文件备份在 `/var/backups/xq-proxy-before-upgrade-<UTC 时间>-<随机>`，本机 2026-11-28 的是 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252`，2026-11-29 的是 `/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9`，2026-12-11 的是 `/var/backups/xq-proxy-before-upgrade-20261211T151600Z-aa47182a`。更早的两处归档旧控制器都落后于现场，不能将旧版本覆盖回去。迁移前需安装 conntrack，并核对当前网关、专用 UID、Karing 端口、本地 DNS 端口（`40`，且 `ip_unprivileged_port_start` 大于 40）及保留路由/conntrack 资源，不能直接复制本机动态状态。

修改或迁移控制器前，可先运行离线回归测试，第二、三项分别演练 `upgrade.py` 和 `install.py`，第四项（2026-11-28 修订新增）测 `proxy.bash` 的函数；它们只使用临时文件和模拟命令层，不需要 root 或联网（路径与[从零复现指南](../WSL_TUN/WSL-从零复现指南.md)一致，仓库不在 `~/vpsinit` 时按实际位置调整）：

```bash
python3 -I "$HOME/vpsinit/WIKI/WSL_TUN/scripts/xq-proxy/test_dns_reliability.py"
python3 -I "$HOME/vpsinit/WIKI/WSL_TUN/scripts/xq-proxy/tests/test_upgrade.py"
python3 -I "$HOME/vpsinit/WIKI/WSL_TUN/scripts/xq-proxy/tests/test_install.py"
python3 -I "$HOME/vpsinit/WIKI/WSL_TUN/scripts/xq-proxy/tests/test_proxy_bash.py"
```

普通 VPS 通常没有 Windows 宿主机网关。它需要显式配置真实 SOCKS5 上游；不要把本机的默认网关探测逻辑照搬为 VPS 的代理地址。

本页没有记录密码、API Key、订阅内容或账号令牌。`WSL_TUN` 与 `VPS_TUN` 目录中的本页副本内容相同，修改时两处同步。
