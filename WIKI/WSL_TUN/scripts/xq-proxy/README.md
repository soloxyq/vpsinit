# WSL 全流量代理脚本说明

本目录是 [WSL 从零复现指南](../../WSL-从零复现指南.md) 使用的全部程序副本，对应 WSL 中的 `xq-proxy.service`，作用于当前 WSL 网络命名空间中的全部普通程序。它与 VPS 方案中的用户级 `xq-user-proxy`、独立命名空间 `xq-tun` 不同，不能混用服务或控制器。

本目录当前源文件为 **2026-12-11 修订 G**，已部署机器仍按修订 F 记录（下表首四行：只改控制器，`xq-proxy.service`、`proxy.bash` 和启动复位单元与修订 D 相同；`install.py`、`upgrade.py` 的发布表和测试同时修改，见下文“2026-12-10 修订 F”）：在同日的修订 E（`check` 命令和上游探测，见下文“2026-12-10 修订 E”）之上删掉 2026-11-28 之前的迁移代码。修订 E、F 都已通过离线、命名空间（含 root）、变异测试与独立代理审查；2026-12-10 15:47（+08:00）由用户在 `workpcchris` 用 `upgrade.py --install` 从修订 D 直接升级到修订 F（只替换控制器，备份 `/var/backups/xq-proxy-before-upgrade-20261210T074753Z-3eb17690`；修订 E 没有单独部署），OFF 13 条、ON 22 条 PASS，OFF 时 `check` 为 3，ON 时 `check` 为 0、`status --upstream` 为 0，重复 ON 不重启核心，ON 状态下重启发行版后 `boot-off` 由修订 F 复位为 OFF（`controller 2286fa54b7c1`），修订 F 的 OFF 也在本机拆过运行中的 ON，见[部署记录](../../WSL-全流量代理部署记录.md)。2026-12-11 07:16（America/Los_Angeles）用户又在原机器上用 `upgrade.py --install` 从 2026-11-28 修订直接升级到修订 F（替换控制器、`xq-proxy.service` 和 `proxy.bash` 并 `daemon-reload`，备份 `/var/backups/xq-proxy-before-upgrade-20261211T151600Z-aa47182a`；没有经过修订 A 至 D），OFF 13 条、ON 22 条 PASS，OFF 时 `check` 为 3，ON 时 `check` 为 0、`status --upstream` 为 0，ON 状态下虚拟机冷启动后 `boot-off` 由修订 F 完成（`controller 2286fa54b7c1`），重复 ON 和修订 F 的 OFF 没有在原机器上执行，见部署记录的“2026-12-11 原机器升级到修订 F 与验收”。修订 D（控制器和 `xq-proxy.service` 改动；`upgrade.py`、`install.py` 和测试同时修改，见下文“2026-12-09 修订 D”）通过离线、命名空间（含 root）、变异测试与独立代理审查后，2026-12-09 19:06（+08:00）由用户在 `workpcchris` 用 `upgrade.py --install` 从修订 C 原地升级（替换控制器与 `xq-proxy.service` 并 `daemon-reload`，备份 `/var/backups/xq-proxy-before-upgrade-20261209T110647Z-41fd7157`），OFF 13 条、ON 22 条 PASS，实测 `SIGHUP` 后核心拒绝重载（`reload service: decode config at stdin`）、PID 不变、路由仍在，ON 状态下重启 WSL（虚拟机冷启动）后 `boot-off` 由修订 D 复位为 OFF（`controller 51cacb56db50`），运行至 2026-12-10 15:47。修订 C（只改控制器；`upgrade.py` 和 `tests/host-accept.py` 同时修改，见下文“2026-12-09 修订 C”）于同日 15:55 部署到 `workpcchris`（备份 `/var/backups/xq-proxy-before-upgrade-20261209T075525Z-2ef8a013`）并运行至 19:06，OFF 13 条、ON 22 条 PASS，冷启动 `boot-off`（`controller 072373a8e6c1`）与 root 命名空间测试均通过。修订 B 为 2026-12-05 修订（在 2026-12-04 修订 A 基础上补齐损坏状态跨中断可重入恢复、systemd 状态精确查询与过渡态识别、下次开机复位单元独立自检、普通用户免密码 `--fingerprint`/`--quick` 查询与 `upgrade.py --list` 备份清点）。2026-12-04 修订 A 已在 `workpcchris` 完成离线/隔离测试、原地升级、回滚演练、再升级、`host-accept.py` 与 ON 态冷启动 `boot-off` 复位验收，见 [部署记录](../../WSL-全流量代理部署记录.md) 与 [从零复现指南](../../WSL-从零复现指南.md) 第 9、12 节。更早的 2026-11-28 修订曾于 2026-11-29 00:33 由用户在自己的终端从干净的 OFF 用 `upgrade.py` 部署到原机器（America/Los_Angeles 时间），00:33–00:46 完成验收，运行至 2026-12-11 07:16；2026-11-27 修订在原机器上从 2026-11-28 02:18:37 运行到 2026-11-29 00:33（备份 `/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9/`），2026-11-14 版本运行至 2026-11-28 02:18:37，2026-11-15 修订从未部署：

| 版本 | 文件 | SHA256 | 状态 |
| --- | --- | --- | --- |
| 2026-12-11 修订 G（本目录） | `xq-proxyctl` | `704305c42dcc35f472382e48a1581ebf8c4a578fd12e1f1722e30e4d187fd4f7` | 当前源文件，先校验状态字段类型 |
| 2026-12-10 修订 F（本目录） | `xq-proxyctl` | `2286fa54b7c1151040aa4abb5abd48150db2792ab3b18e9fc9b179a4d71fa66d` | `workpcchris` 2026-12-10 15:47 起运行，原机器 2026-12-11 07:16 起运行（从 2026-11-28 修订直接升级），验收通过；修订 F：在修订 E 之上删掉 2026-11-28 之前的迁移代码（旧版 TUN resolver 的恢复、DNS 入口 1053 → 40 的迁移、旧形态 `18402` 的替换），只在不受支持的手工状态下行为不同 |
| 2026-12-10 修订 F（本目录） | `xq-proxy.service` | 与修订 D 相同 | 不变 |
| 2026-12-10 修订 F（本目录） | `proxy.bash` | 与 2026-12-05 相同 | 不变 |
| 2026-12-10 修订 F（本目录） | `xq-proxy-boot.service` | 与 2026-11-14 相同 | 不变 |
| 2026-12-10 修订 E | `xq-proxyctl` | `b326a0d8d087cba04af7036d57c6803bf348769b5a6889ce0c610928c29d968f` | 没有单独部署，改动都在修订 F 中；修订 E：`check` 命令，退出码 0–4（第 5 条）；默认 DNS 探测失败时以核心账号绕过核心、经 Karing 探测上游并复测，`status --upstream`（第 18 条）；OFF 状态只在核心确定已停止时报告同名 `xq-tun`（第 20 条后续） |
| 2026-12-10 修订 E | `xq-proxy.service` | 与修订 D 相同 | 不变 |
| 2026-12-10 修订 E | `proxy.bash` | 与 2026-12-05 相同 | 不变 |
| 2026-12-10 修订 E | `xq-proxy-boot.service` | 与 2026-11-14 相同 | 不变 |
| 2026-12-09 修订 D | `xq-proxyctl` | `51cacb56db500d114e9b97d72b052b5972b6aab75be17d5c1d58de864e0d5712` | `workpcchris` 2026-12-09 19:06 至 2026-12-10 15:47 运行，验收通过；修订 D：DoH 预检改发 `POST`（第 22 条）；配置中重复的键算偏离（第 23 条）；OFF 状态分清“存在残留”和“无法核实”（第 20 条）、报告挡住开启的 `xq-tun` 接口（第 20 条），`--quick` 不把 VPN 等别人的路由算作残留（第 20 条）；第 23 条和第 20 条这三项只由测试覆盖 |
| 2026-12-09 修订 D | `xq-proxy.service` | `db2771ef112ad6a1b4f54ca3ef74dc13cc2bd0fdf14edba84823f9592ff19bab` | `workpcchris` 2026-12-09 19:06 起运行，原机器 2026-12-11 07:16 起运行，验收通过；修订 D：`StandardInput=file:/etc/xq-proxy/sing-box.json`、`ExecStart=/usr/bin/sing-box run -c stdin`，`SIGHUP` 不再让核心重建 TUN（第 17 条） |
| 2026-12-09 修订 D | `proxy.bash` | 与 2026-12-05 相同 | 不变 |
| 2026-12-09 修订 D | `xq-proxy-boot.service` | 与 2026-11-14 相同 | 不变 |
| 2026-12-09 修订 C | `xq-proxyctl` | `072373a8e6c1f20ae80e5548fd6d4fce1e8603924bad48922b442a1075e6cf9a` | `workpcchris` 2026-12-09 15:55 至 19:06 运行，验收通过，已被修订 D 替换；修订 C：损坏 `state.json` 改名留存后的 OFF 先停止 DNS 改写再删映射（第 13 条）；改名与写入恢复记录之间被中断时补完恢复记录（第 20 条） |
| 2026-12-09 修订 C | `xq-proxy.service` | 与 2026-12-04 相同 | 不变 |
| 2026-12-09 修订 C | `proxy.bash` | 与 2026-12-05 相同 | 不变 |
| 2026-12-09 修订 C | `xq-proxy-boot.service` | 与 2026-11-14 相同 | 不变 |
| 2026-12-05 修订（修订 B） | `xq-proxyctl` | `a77a5d894e086bff364f2dbdecb58ebec5a6fded1f677ef194e0f70be7b1d882` | 修订 B：损坏 `state.json` 恢复凭据跨中断持久化、`systemctl show` 校验 `ActiveState`/`SubState`（杜绝查询异常误报干净 OFF）、`xq-proxy-boot.service` 启用状态独立诊断、普通用户免 `sudo` 执行 `fingerprint`/`status --quick` |
| 2026-12-05 修订（修订 B） | `xq-proxy.service` | 与 2026-12-04 相同 | 不变 |
| 2026-12-05 修订（修订 B） | `proxy.bash` | `1a42807ada7fdd57cc6417cec032ef1c4a746ada072efbb6d3e1203b263558c0` | `xq_proxystatus` 支持 `--local`（`sudo`）、`--quick`（免密码）与 `--fingerprint`（免密码）；`workpcchris` 2026-12-05 起、原机器 2026-12-11 07:16 起使用 |
| 2026-12-05 修订（修订 B） | `xq-proxy-boot.service` | 与 2026-11-14 相同 | 不变 |
| 2026-12-04 修订（修订 A） | `xq-proxyctl` | `6b45c3c2b2e197204f036e877d95eeda73bff03b51b4c0b38b5481a201bbc4be` | 修订 A：公网 ICMP 拒绝、干净 ON 前 DoH 路径预检、内核实际选路与部署文件检查、区分“没有”与“无法核实”、`prepare` 校验配置内容、消除多次 UID 变更孤儿规则、`state.json` 损坏留存清理、`status --local`/`--fingerprint` |
| 2026-12-04 修订（修订 A） | `xq-proxy.service` | `a8eeb9fecf9561930aa1fadbad0abfcd9454ffa2dd1a0af7a7ff05684ce586eb` | `Restart=always`、`RestartSteps=5`、`RestartMaxDelaySec=60`、`StartLimitIntervalSec=0`（保留 `ConditionPathExists`） |
| 2026-12-04 修订（修订 A） | `proxy.bash` | `d20218c94525aa320e822678f245ca1b3263cbcaff07caff9b8c870e3a191305` | `xq_proxyon` 返回码以控制器为准、优先查询 `icanhazip.com`、清理 `ftp_proxy`/`FTP_PROXY` |
| 2026-12-04 修订（修订 A） | `xq-proxy-boot.service` | 与 2026-11-14 相同 | 不变 |
| 2026-11-28 修订 | `xq-proxyctl` | `a744affb0ad67a346c80622f0a85a247aa9a4a2e4d9ee7ea0a7a86321781ab78` | 原机器 2026-11-29 00:33 至 2026-12-11 07:16 运行，验收通过，已被修订 F 替换；旧文件在升级备份 `/var/backups/xq-proxy-before-upgrade-20261211T151600Z-aa47182a/` 中 |
| 2026-11-28 修订 | `xq-proxy.service` | `0014f835a33806e2086581796cff53fc835c17add212ed8b4505cfdc7c3f29c6` | 原机器 2026-11-29 00:33 至 2026-12-11 07:16 运行，已被修订 D 的单元替换，旧文件在同一备份中；比 2026-11-27 多 `ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare` |
| 2026-11-28 修订 | `proxy.bash` | `b581cc3edfdeb8c2ddc31e427929aab6f0375aef9f37061b99e5baba423a2d9c` | 原机器 2026-11-29 00:33 至 2026-12-11 07:16 运行，已被 2026-12-05 的版本替换，旧文件在同一备份中；2026-11-14 以来第一次改动 |
| 2026-11-28 修订 | `xq-proxy-boot.service` | 与 2026-11-14 相同 | 不变，2026-11-29 升级时没有替换 |
| 2026-11-27 修订 | `xq-proxyctl` | `13d565953691edf55f28845e2d86b415f7b9db5cfc37bc9631aa9bfadeb6be5e` | 原机器 2026-11-28 02:18:37 至 2026-11-29 00:33 运行，验收通过，已被替换；旧文件在升级备份 `/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9/` 中 |
| 2026-11-27 修订 | `xq-proxy.service` | `bb58a34dfd8f4df94b5624baf4b4ef5ace20f92ff71964f5de992a404a3b97e0` | 同上；比 2026-11-14 多 `CAP_NET_BIND_SERVICE` |
| 2026-11-27 修订 | `xq-proxy-boot.service`、`proxy.bash` | 与 2026-11-14 相同 | 不变，2026-11-28 升级时没有替换 |
| 2026-11-15 修订 | `xq-proxyctl` | `73c988924fb669fa28512e2b0153d7e996c5a3708105dbc4311ae8ace282e1f3` | 从未部署，已被取代；其余三个文件与 2026-11-14 相同 |
| 2026-11-14 | `/usr/local/sbin/xq-proxyctl` | `6bf4c30a0fd4e5bb42d519aa7ddf586a09ebd1fe2ed65eec55d8b6a136880708` | 原机器 2026-11-14 20:01 至 2026-11-28 02:18:37 运行，已被替换；旧文件在升级备份 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252/` 中（见“升级已有安装”） |
| 2026-11-14 | `/etc/systemd/system/xq-proxy.service` | `c1d5352ada541ee0eccfbe8381181e83c451b5f3cf44c3788ceb0573ce412a37` | 同上，不单独启用 |
| 2026-11-14 | `/etc/systemd/system/xq-proxy-boot.service` | `5c71563b0b722546bc3995f06f345c02d6d311565233ed39368d97e1be3560e4` | 与 2026-11-27、2026-11-28 修订相同，原机器仍在用，唯一启用的单元 |
| 2026-11-14 | `~/.config/xq/proxy.bash` | `7497fe2cdac850694e68e4b23867b87223638bf9c46433db33c58f6ba5928799` | 与 2026-11-27 修订相同；原机器由 `.bashrc` 加载，用到 2026-11-29 00:33，已被 2026-11-28 修订替换；旧文件在升级备份 `/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9/` 中 |

`upgrade.py`、`install.py`、测试和文档的 SHA256 见 [SHA256SUMS](../../SHA256SUMS)。

2026-11-28 修订相对 2026-11-27 修订（原机器 2026-11-29 升级前运行的版本）的改动，出自用户 2026-11-28 的决定（TUN 不接管 Docker；ON 时私网地址像 VPS 方案那样从 `eth0` 直连；放行 Windows 发起的连接的回包），以及对 Gemini 就 2026-11-27 修订提出的 15 条意见的核实（没有一条能让流量直接绕过代理，最坏的结果都是失败关闭；逐条结论见部署记录的“2026-11-28 下午：冷启动观察与 Gemini 审查”，只改文档的几条见“已知限制”）：

- 只接管 WSL 根网络命名空间中本机进程发出的流量：新加的策略规则都带 `iif lo`，`18402` 由 `lookup 20260` 改为 `iif lo lookup 20260`；防直连规则去掉 `forward` 链。转发的流量（Docker 网桥、其他网络命名空间、虚拟机）按主表转发，不经代理、不被过滤；容器自己设置代理。见“路由”“已知限制”。
- ON 期间，除核心外每个 UID 发往私网地址的流量从 `eth0` 直连。范围与 VPS 方案相同：IPv4 `10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.0.0/16`、`224.0.0.0/4`、`255.255.255.255`，IPv6 `fc00::/7`、`fe80::/10`、`ff00::/8`（策略规则 `18390`–`18395`、IPv6 `18390`–`18392`，防直连规则的集合 `lan_v4`、`lan_v6`）。Windows 宿主 `172.21.32.1` 和 `eth0` 的子网都在 `172.16.0.0/12` 中，所以 ON 期间 Windows 经 WSL IP 访问 WSL 内的服务也能收到回包（2026-11-27 修订中会失败）。见“防直连规则”“已知限制”。
- DNS 接管不变：非核心的 IPv4 TCP/UDP 53 一律改写到 `127.0.0.1:40`，IPv6 DNS 拒绝。另加策略规则 `18388`、`18389`，排在私网规则之前，把本机发出的 53 端口流量送进表 `20260`（IPv6 为不可达）。见“DNS 接管”。
- 防直连规则：IPv6 不进只有 IPv4 的 TUN（第 5 条，单独计数）；源路由在私网放行之前拒绝（第 8–10 条）；核心的 socket 只能到 Karing（第 14 条）；没有 socket 的私网包和 IPv6 控制包放行（第 18、19 条），最后一条 reject 只剩真正的异常。见“防直连规则”。
- 核心启动记录：`xq-proxy.service` 新增 `ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare`；`attach` 只为这次启动的记录附加路由，不再写 `state.json`；ON 只在 `attach` 确认了 systemd 现在这次启动之后才完成。失败的 ON 之后由 systemd 自动重启的核心不再完成那次 ON。见“ON 与 OFF 的顺序”。
- 控制器的每个命令和 `install.py` 在宿主（PID 1）的网络命名空间以外、或 PID 1 不是 systemd 时拒绝。见“使用”“首次安装器”。
- 控制器、`install.py`、`upgrade.py` 核对核心单元的能力和以 root 执行的 `prepare`、`attach`，源文件和 systemd 已加载的单元都核对；`upgrade.py` 只为权限或属主重写的单元也执行 `daemon-reload`。见“首次安装器”“升级已有安装”。
- `proxy.bash`（2026-11-14 以来第一次改动）：`xq_proxyoff` 在 OFF 成功后返回 0 并打印 `直连出口 IP`；`xq_proxystatus` 拒绝参数。新函数只在新开的 Bash 或 `source ~/.bashrc` 之后生效。见“使用”。
- `status` 的状态行、只阻断形态的说明和三种新的 `提示：` 行；严格 `rp_filter` 只在 Windows 宿主不在私网范围内时报告；`atomic()` 改名之后也 `fsync` 所在目录。见“检查”。

2026-11-27 修订相对 2026-11-14 版本（原机器 2026-11-28 升级前运行的版本）包含 2026-11-15 的两处改动：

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

2026-11-28 修订的验证状态：离线测试、一次性网络命名空间中 root 和 rootless 的测试，以及设计和实现两轮审查（结果和范围见“测试”）；2026-11-29 部署到原机器并通过宿主验收（America/Los_Angeles 时间；经过见“升级已有安装”，数据见 [部署记录](../../WSL-全流量代理部署记录.md) 的“2026-11-29 部署与验收”）：

- `upgrade.py --check` 和 `--install` 第一次在宿主上运行 2026-11-28 修订的版本，计划和输出与预期一致。00:33:17 第一次 ON，状态健康。只读核对：四个已安装文件与本目录相同；策略规则与“路由”所列相同；防直连规则有 4 条链、2 个集合，`output` 链 20 条，没有 `forward` 链；已加载的单元以特权执行 `prepare` 和 `attach`，`NeedDaemonReload=no`；`InvocationID` 等于核心启动记录的 `invocation`，`loaded` 为 `true`；`state.json` 的阶段为 `active`，没有 `running_*` 项。
- 私网直连：普通账号 `ping` Windows 宿主得到回应，由第 11 条放行；`ip -4 route get` 对 `1.1.1.1` 为 `dev xq-tun table 20260`，对 `172.21.32.1` 为 `dev eth0`，对它的 UDP 53 为 `dev xq-tun table 20260`，对 `192.168.1.1` 为 `via 172.21.32.1 dev eth0`。
- Windows 发起的连接：ON 时 Windows 的 `curl.exe` 访问 WSL IP 上的 `python3 -m http.server 8000`，得到 200（2026-11-27 修订中这一项会失败）。
- 重复 ON 没有重启核心（MainPID 不变）；新函数的 `xq_proxyoff` 返回 0，之后为干净的 OFF。
- ON 标记仍在时的虚拟机冷启动（内核 00:44:42 启动，`dummy0` 随之消失）：2026-11-28 修订的 `boot-off` 在 00:44:37 完成（`controller a744affb0ad6`；刚启动时日志的时间可能比 `uptime -s` 早几秒），`journalctl -b` 中没有更早的记录，重新进入后为 OFF，之后 ON 健康。
- 计数：`xq-tun` 的 RS 由第 5 条丢弃，冷启动之后 `eth0` 的 RS 由第 19 条放行，最后一条 reject 为 0，见“防直连规则”。

重启之后没有做指南第 9 节的 OFF 联网检查和第二终端检查，`boot_id` 也没有记下（内核启动时间说明虚拟机重启了）；重启之前 OFF 的直连出口查询成功。宿主上没有观察到、只由测试覆盖的：Docker（原机器没有安装）、替换旧的 `18402`（这次从干净的 OFF 升级）、失败的 ON 之后由 systemd 自动重启的核心（`status` 的 `上一次 xq_proxyon 没有完成…`）、被清空的防直连规则、开启的 IPv4 转发；从源端口 53 连入的对端同样没有观察到，它只按代码推断，没有测试（见“已知限制”）；`--rollback` 没有执行。

验证状态：2026-11-27 修订经过离线测试、一次性网络命名空间中的测试和四轮独立审查（范围见“测试”），2026-11-28 部署到原机器并通过宿主验收（America/Los_Angeles 时间；经过和数据见 [部署记录](../../WSL-全流量代理部署记录.md) 的“2026-11-28 部署与验收”）：

- 02:18:44 第一次 ON 返回 0、状态健康。部署后只读核对：`127.0.0.1:40` 的 TCP/UDP socket 由核心的 MainPID 以 uid 999 持有，`1053` 没有监听；内核中的防直连规则与状态文件记录的摘要和来源一致（`full`）；表 `20260` 有 TUN 默认路由、IPv4 黑洞和 IPv6 不可达路由；`xq-tun` 只有 `172.30.255.1/30`，IPv6 已关闭。计数见“防直连规则”。
- 03:17:29 重复 ON 没有重启核心（MainPID 不变）；03:17:40 OFF 之后状态为干净的 OFF、退出 0，这是新 OFF 第一次在宿主上运行。
- 03:17:58 再次 ON 之后 `wsl --terminate Ubuntu`：WSL 虚拟机没有随之重启（`boot_id` 不变，测试留下的 `dummy0` 仍在），由此推断 ON 留下的规则和路由在发行版停止期间留在内核中、由 03:18:47 的 `boot-off` 在启动过程中清除（停止期间无法列出，完成日志不论有没有残留都是同一句）；重新进入后不 ON 时状态为干净的 OFF，指南第 9 节的 OFF 联网检查通过。随后 ON、OFF，`xq-proxy-boot.service` 仍为 `active`：OFF 不再停止它。03:20:15 再次 ON，状态健康。
- 第二终端检查由 Claude 在 03:23:13 用新的交互式 bash（`bash -ic`，像新终端一样经 `~/.bashrc` 加载 `proxy.bash`）复现，不是用户执行的：函数已加载、没有 `*_proxy` 变量、`getent ahostsv4 ip.sb` 成功；之后的 `status` 仍为健康的 ON，核心 PID 不变。

截至 03:23 的验收，宿主上还没有观察过：虚拟机冷启动后的 `boot-off`（这次重启保留了虚拟机）、`eth0` 自己的 IPv6 RS/MLD 计入最后一条 reject、入口回包规则真正丢包、ON 期间从 Windows 经 WSL IP 访问 WSL 内的服务（2026-11-27 修订中会失败，2026-11-28 修订放行）。前两项当天下午观察到了：虚拟机在 16:26:32 和 16:27:09 两次冷启动（第一次只运行约 28 秒），两次 `boot-off` 都由 2026-11-27 控制器正常完成；冷启动之前最后一个事件是 03:20:15 的 ON，所以第一次正是内核干净、ON 标记仍在的 `boot-off`。用户 16:28:21 执行 `xq_proxyon`，核心重启，之后只读的状态检查健康、返回 0。`eth0` 的 RS 见“防直连规则”。第四项 2026-11-29 在 2026-11-28 修订下观察到了，见上文 2026-11-28 修订的验证状态。只由测试覆盖的部分见“测试”。

原机器此前验收过的是 2026-11-14 版本：隔离测试，以及宿主 DNS、HTTPS、重复开关、核心停止和 resolver 重建模拟验收，详见部署记录。2026-11-27 只读核对：原机器四个已安装文件与上表的 2026-11-14 值逐字节相同，只有 `xq-proxy-boot.service` 启用；部署后已有三次完整的发行版启动（2026-11-15 06:21、2026-11-27 16:10 和 19:58），每次 `xq-proxy-boot.service` 都在用户会话之前完成 `boot-off`、复位为 OFF，之后手动 ON 都记录 `on completed: configuration and default DNS healthy`。指南第 9 节要求的 OFF 时联网检查和第二终端检查没有记录，所以只能说“完整启动后 boot-off 复位为 OFF、随后手动 ON 正常，已观察三次”，那一版的重启验收没有完成；新机器仍须完整执行第 9 节。旧版控制器在 ON 时改写 `/etc/resolv.conf`，已被替换；不要用旧归档或 2026-11-13 的迁移包覆盖本目录。

## 2026-12-10 修订 F

出自 [TUN 方案对比](../../../TUN方案对比.md) WSL 清单“可选”中的一项：删掉 2026-11-28 之前的迁移代码。用户 2026-12-10 的要求（原话）：“删掉 2026-11-28 之前的历史迁移代码（约 200–300 行：旧 172.30.255.2 resolver 恢复、1053 → 40 端口迁移、旧 18402 替换）：行为不变的纯减负重构”。在同日的修订 E 之上做，修订 E 的改动都在其中；受管文件中只有控制器改动（3685 行减为 3509 行：删 259 行、加 83 行），`install.py` 同时修改（见下），`xq-proxy.service`、`proxy.bash` 和启动复位单元与修订 D 相同，`upgrade.py --install` 只替换控制器，不需要 `daemon-reload`。2026-12-10 15:47 由用户在 `workpcchris` 从修订 D 直接升级并通过验收，见下文“部署”和[部署记录](../../WSL-全流量代理部署记录.md)。

删掉的：

- 旧版 TUN resolver（`nameserver 172.30.255.2` 或旧管理标记，只有 2026-11-14 之前的控制器写过）的识别、迁移和恢复：`recovery_snapshot`、`refreshed_baseline`、`restore_resolver`、`current_dns_managed`、`managed_dns`、`nameservers`、`WSL_RESOLV`、`TUN_DNS`、`DNS_HEADER`，ON、OFF 和 `status` 中用到它们的分支，以及 `仍残留旧版 TUN resolver；需要迁移回原 DNS`、`原 DNS 恢复备份不可用`、`原 DNS 备份无效，且无法核实 WSL 原 DNS；保留保护规则，拒绝误恢复 TUN DNS`、`拒绝恢复无效或指向 TUN 自身的 DNS 备份` 四条消息。
- DNS 入口从 `127.0.0.1:1053` 迁到 `40`：`recorded_entry`、`entry_moved`、`entry_move_pending`、`leave_old_entry` 和 `moved_from` 参数，`status` 的 `DNS 入口已改为 127.0.0.1:40，记录中的 DNS 映射仍可能指向旧入口 127.0.0.1:1053…；请执行 xq_proxyon 迁移`，ON 的迁移步骤和 journal 事件 `DNS entry moves from 127.0.0.1:1053 to 127.0.0.1:40: …`，以及重复 ON 重启核心的原因 `DNS 入口已从 127.0.0.1:1053 改为 127.0.0.1:40`。
- 旧形态的 `18402`（2026-11-27 及更早的 `lookup 20260`，不限入接口）：`legacy_rule`、`rule_selector` 和 `owned_rule` 中把它认作本功能规则的分支、ON 的替换、`attach` 的专门拒绝和两条消息（`…上仍是上一版本的规则（不限入口设备）…`、`…上一版本的规则排在本功能的规则之后，无法只删除它…`），以及 OFF 删除规则的第二遍。
- `save()` 去掉 2026-11-27 修订运行版本摘要（`running_config_digest`、`running_core_digest`）的一步：没有任何代码读它们。从更早的版本升级后、第一次 ON 之前，状态文件因此保留这两项，第一次 ON 写下新记录后与修订 E 相同。

保留的，为了行为不变和回滚：

- 首次 ON 对悬空、循环或指向自身的 resolv.conf 链接的拒绝（`当前 DNS 无法安全备份，拒绝开启代理…`），以及首次 ON 写下的 `resolver_before`（形状不变，没有代码读它）。
- 每份新记录照旧写 `dns_port=40`（`set_aside_state`、`install_guard` 和首次 ON 三处）：回滚到修订 E、D 或 2026-11-28 修订时，它们会把没有 `dns_port` 的记录当作指向 1053、要迁移。
- `ENTRIES` 中的 1053：zone `20262` 中以 `127.0.0.1:1053` 为源或目的的连接仍算本功能的，与 `upgrade.py` 的 `zone_kind()` 一致。
- `install_routes()` 的 `replace_legacy` 参数：它还决定是否替换上一个核心 UID 的 `18401`，`attach` 照旧什么都不替换。
- `install.py` 对旧版 TUN resolver 的拒绝：它原来借用控制器的 `TUN_DNS`、`DNS_HEADER`、`nameservers()`、`managed_dns()`，现在这几项在 `install.py` 自己里（`STALE_HEADER`、`STALE_TUN_DNS`、`stale_nameservers()`），结果逐字节相同。`upgrade.py` 本来就有自己的检查，不变。

行为只在不受支持的手工状态下不同。`install.py` 只做首次安装；`upgrade.py` 只在严格干净的 OFF 下升级，拒绝旧版 TUN resolver、`18400`–`18402` 上的任何规则和 zone `20262` 中的任何连接；所以按指南安装或升级的机器走不到下面这些情形，它们只来自在 ON 状态下手工把 2026-11-27 及更早的控制器换成新版本，或手工改动：

- 旧形态的 `18402`（`ip rule show` 显示为 `18402: from all lookup 20260`，没有 `iif lo`）算别人的规则。干净 ON 拒绝：`Reserved policy routing priority is already in use (-4: 18402; reserved: 18388–18395, 18400–18402)`（IPv6 为 `-6: 18402; reserved: 18388–18392, 18402`）。已是 ON 时的 ON 和 `attach` 拒绝：`策略路由优先级 18402（-4）已有不属于本功能或被改动的规则；guard 保留，拒绝覆盖`。OFF 和 `boot-off` 保留它、照常完成；OFF 状态的 `status` 不把它算作残留；ON 状态下 `status` 报 `IPv4 TUN 路由规则缺失或不匹配`（IPv6 为 `IPv6 阻断路由规则缺失或不匹配`），无论本功能的 `18402` 是否也在。手工删除时先 `xq_proxyoff`（OFF 删掉本功能自己的 `18402`，保留旧规则），再用 `ip -4 rule show pref 18402`、`ip -6 rule show pref 18402` 确认剩下的是没有 `iif lo` 的旧规则，然后执行 `sudo ip -4 rule del pref 18402 lookup 20260`、`sudo ip -6 rule del pref 18402 lookup 20260`。这两条命令不区分有没有 `iif lo`：ON 时执行，删掉的可能是本功能现在的规则（带 `iif lo`），本机发往公网的流量随即被防直连规则拒绝（不会直连），要再执行 `xq_proxyon` 补回。
- resolv.conf 中的 `nameserver 172.30.255.2` 或旧管理标记按普通 resolver 对待：首次 ON 不迁移也不拒绝，接管其中的 IPv4 nameserver；`status` 不报；OFF 不碰 resolv.conf。手工遇到时，先把 `/etc/resolv.conf` 恢复成 WSL 的链接（指向 `/mnt/wsl/resolv.conf`）。
- 没有 `dns_port` 的记录（2026-11-14、2026-11-15 版本写下的）照常读：不再报待迁移，下一次 ON 也不迁移。仍指向 1053 的已连接 UDP 映射保留到 OFF 删除它们或连接跟踪过期：在此之前，这些 socket 的查询发往 `127.0.0.1:1053`（非特权端口，同机任何用户都能监听），不是直连。
- OFF 状态残留的那句改为 `OFF 状态仍有代理核心或防火墙残留`（修订 E 及以前为 `…代理核心、防火墙或 TUN DNS 残留`）。

“行为不变”的证据（2026-12-10，`workpcchris`，由 Claude Code 运行；没有运行已安装的控制器，root 的命名空间测试经 `sudo` 在新建的网络命名空间中运行）：

- 测试：离线和命名空间测试见“测试”。删去的 25 个用例构造 2026-11-28 之前的状态、断言迁移或调用删掉的函数，其中仍走到现有路径的按现在的形态改写；把旧 `18402` 当作本功能残留的用例改用现在形态的规则；新增两组钉住上面两项有意的变化：旧 `18402` 在两个族上的干净 ON、重复 ON、`attach`、OFF、`boot-off`，旧版 TUN resolver 在首次 ON、`status`、OFF。命名空间测试去掉入口迁移一组和旧 `18402` 一段，另在真实内核上核对：有 `18402 lookup 20260`（IPv4 和 IPv6）时 ON 拒绝，OFF 保留它。修订 F 的测试对修订 E 的控制器运行，只有钉住这些有意变化的用例失败。
- 差分：修订 E 的测试模块分别驱动修订 E 和修订 F 的控制器，记下每个用例发出的命令、写下的文件、输出、journal 和退出码，按约定的规范化比较（沙箱路径、控制器哈希前缀、临时文件名、留存文件的时间戳、`resolver_before`、相邻且相同的 `ip -N -j <族> rule show` 合并、OFF 残留那句的新写法）。按在修订 E 上走到了哪些迁移代码分三类：没有走到的 152 个用例中 150 个相同，另两个，一个经 `install.py` 读修订 F 删掉的名字，一个是按第 N 条命令注入故障的扫描（修订 E 的 OFF 删完规则后为旧 `18402` 再列一次规则，修订 F 少了这个注入点，按注入的命令对齐后相同）；只走到重复 ON 刷新原 resolver 基线的 26 个中 23 个相同，另 3 个是同类的扫描、直接调用删掉的函数、断言基线被刷新（刷新只改 `resolver_before`，没有代码读它；保留下来的用例走到它 24 次，都没有改变记录）；构造 2026-11-28 之前状态的 37 个按预期不同。80 种 resolv.conf 形态下 ON、OFF、`status` 的结果在规范化后都相同。
- 中断扫描：让每条改动命令失败或在它之后中断，比较之后的输出、记录、journal 和后续命令，按场景、注入方式、命令序号和命令本身对齐：ON、OFF 和 `boot-off` 694 处，从 2026-11-14、2026-11-27、修订 D 升级后和全新安装后 1070 处，开机复位 1290 处，规范化之后都没有差异（修订 F 保留旧记录中的 `running_*` 两项，单独核对过方向）。同一比较对一个故意改错删除计数的修订 F 报出 694 处中的 638 处差异。
- 回滚：修订 F 写下的 6 种记录（干净 ON 完成；ON 在装上第一份防直连规则之前、之后被中断；OFF、`boot-off` 收敛；损坏记录留存后收敛）交给修订 E、修订 D 和 2026-11-28 修订的控制器：没有入口迁移，没有旧 resolver 的提示，干净 OFF 的 `status` 为 0，首次 ON 走干净路径。
- `upgrade.py` 演练（临时根目录）：从已登记的 8 个发布版（2026-11-14 至修订 D）各按 5 种顺序升级到修订 F，检查、安装、验收、回滚到原版本再升级，40 种的结果与升级到修订 E 相同，差别只在其中 6 种的状态文件：从 2026-11-14、2026-11-15、2026-11-27 升级、第一次 ON 之前就 OFF 或冷启动时，修订 F 保留旧记录中的 `running_*` 两项；另用最终的 `upgrade.py` 演练从修订 E 升级到修订 F，5 种顺序与从修订 D 升级相同。
- 变异测试：对修订 F 的改动做 52 个变异，47 个被测试发现；3 个等价：重复 ON 在记录没有 `dns_port` 时另行重启核心（两种写法，这之前 `install_guard()` 总已写回 40），以及 `save()` 再去掉 `running_*`（没有代码读它们）；另 2 个起初没被发现：重复 ON 又删掉记录没有 `dns_port` 时的映射、干净 OFF 下旧版 TUN resolver 让 OFF 要求 conntrack，补成断言后都被发现。脚本和结果在 `/home/wsl/xq-verify/revf-mut/`。

部署：与修订 E 相同（见下文“2026-12-10 修订 E”的部署步骤），`--check` 应只替换控制器（`51cacb56…` → `2286fa54…`），ON 状态下重启后应记 `boot-off completed: … controller 2286fa54b7c1`。2026-12-10 15:47 在 `workpcchris` 执行时，用户依次执行 OFF、`--check`、`--install`、`check`（3）、ON；Claude Code 随后只读核对 `check`（0）、`status --upstream`（0）、`host-accept.py --expect on`（22 条 PASS），并执行一次重复 ON（核心 PID 不变）；ON 状态下重启发行版后 `boot-off` 删掉 17 条规则、2 条路由和防直连表，复位为 OFF，随后的虚拟机冷启动计数为 0，重启后再 ON 22 条 PASS。16:50 用户执行修订 F 的 OFF（拆掉运行中的 ON：17 条规则、2 条路由和防直连表，停止核心），OFF 状态 `host-accept.py --expect off` 13 条 PASS、`check` 为 3、`status --upstream` 为 0、`getent` 与直连的 `curl` 正常，再 ON 22 条 PASS，见[部署记录](../../WSL-全流量代理部署记录.md)的本机实录。

2026-12-11 07:16（America/Los_Angeles）原机器从 2026-11-28 修订直接升级到修订 F，没有经过修订 A 至 D（这条路径此前只由上面的 `upgrade.py` 演练覆盖）。`--check` 的计划是替换控制器（`a744affb…` → `2286fa54…`）、`xq-proxy.service`（`0014f835…` → `db2771ef…`）和 `proxy.bash`（`b581cc3e…` → `1a42807a…`），启动复位单元不变，需要 `daemon-reload`。用户依次执行 OFF（由 2026-11-28 修订的控制器）、`--check`、`--install`、`source ~/.bashrc`、`host-accept.py --expect off`（13 条 PASS）、`check`（3）、ON、`host-accept.py --expect on`（22 条 PASS）、`check`（0）；ON 状态下 `wsl --shutdown` 冷启动后记 `boot-off completed: … (0 rules, 0 routes, guard table absent, core not running); controller 2286fa54b7c1`，重新进入后为 OFF，再 ON 22 条 PASS。Claude Code 只读核对：升级前，修订 F 的 `host-accept.py --expect on` 对 2026-11-28 修订的部署报 18 条 PASS、4 条 FAIL（三个部署指纹，以及公网 ICMP 一项：`ping 203.0.113.1` 收到核心伪造的回应，即修订 A 所修的问题，此前没有在原机器上测过）；升级后 `check`（0）、`status --upstream`（0）、普通用户的 `status --quick`（0）和 `fingerprint`。重复 ON 和修订 F 的 OFF 没有在原机器上执行，见[部署记录](../../WSL-全流量代理部署记录.md)的“2026-12-11 原机器升级到修订 F 与验收”。

## 2026-12-10 修订 E

出自 [TUN 方案对比](../../../TUN方案对比.md) WSL 清单第 5 条（`check` 命令）、第 18 条（`status` 探测上游），以及第 20 条 OFF 状态一项的后续修正。受管文件中只有控制器改动，`xq-proxy.service`、`proxy.bash` 和启动复位单元与修订 D 相同，`upgrade.py --install` 只替换控制器，不需要 `daemon-reload`；`upgrade.py` 只在 `RELEASES` 中登记新版本，`install.py` 不变。没有单独部署：2026-12-10 `workpcchris` 从修订 D 直接升级到包含它的修订 F（见上文“2026-12-10 修订 F”）。

### `check` 命令（第 5 条）

`sudo xq-proxyctl check` 给脚本和定时任务用：它运行完整的 `status`（ON 时包括默认 DNS 探测和下文的上游探测），再按 `status` 自己读到的开关和防直连规则给出退出码，并在 stdout 打印一行 `检查结果：N（…）`：

| 退出码 | 含义 | 结果行 |
| --- | --- | --- |
| 0 | ON，`status` 返回 0，防直连规则是本版本的完整形态 | `检查结果：0（已开启，配置完整，默认 DNS 正常）` |
| 1 | ON，防直连规则已核实（完整形态、其他版本生成而加载后没有变过的 stale，或只阻断形态，都与记录一致），但有别的问题，例如核心未运行、默认 DNS 探测失败、开启没有完成、下次开机复位单元未启用：流量或 DNS 可能不通，但不会直连 | `检查结果：1（已开启，防直连规则已核实：有上文列出的问题，流量或 DNS 可能不通，但不会直连）` |
| 2 | 不能确认没有直连：防直连规则表缺失、与记录不一致或无法列出；检查期间规则变了；或检查没有完成（没有 root、参数不对、不在宿主网络命名空间、状态记录无法读取、控制器出错） | `检查结果：2（…）`；由判定得出时之后是 `处理：…`，规则与记录不一致时两行之间另有 `说明：…`；检查没有完成时只有这一行，原因在括号内，完整报错在 stderr |
| 3 | OFF：不经代理，按设计直连 | `检查结果：3（代理为 OFF：不经代理，按设计直连）`；`status` 列出了问题（残留、无法核实、会让开启被拒绝的连接或接口、开机复位单元）时为 `检查结果：3（代理为 OFF：不经代理；上文列出的问题可能让网络不通或让 xq_proxyon 被拒绝，请按上文处理）` |
| 4 | 已跳过：另一个 `xq-proxyctl` 持有控制锁 | `检查结果：4（已跳过：另一个 xq-proxyctl 正在执行，控制锁被占用；这不算失败，请稍后再执行 sudo xq-proxyctl check）` |

- 0 和 1 都要求规则核实两次：`status` 读一次；`status` 结束后重读状态记录、重新列出规则表再核对一次（`guard_unchanged()`），不同或读不出就是 2（`检查结果：2（检查期间防直连规则发生了变化或无法再次核实：无法确认没有直连）`）。
- 已核实的规则不会让流量直连，依据：每个版本的防直连 `output` 链都是 `policy drop`、以 reject 结束；stale 是加载之后没有变过（摘要与记录一致）、只是不是本版本生成的；只阻断形态拒绝核心以外每个 UID 的新 DNS（发往 53 端口和入口的都拒绝）；别的表里的 accept 不是最终裁决，撤销不了本表的 drop；同名但不是 `inet` 族的表不算本表；`18400` 只匹配从 `xq-tun` 进入的包（本机发出的流量入接口为 `lo`，不会匹配），`18401` 只为核心 UID 选路，而防直连规则只让核心到达记录中的 Karing。ON 或 OFF 中途停下时，nft 先变、记录后写，留下的是“与记录不一致”或“缺失”，即 2，不会是记录之外的已核实形态。
- 规则与记录不一致不一定会直连：`说明：规则被改动不一定会直连（例如清空规则链后默认策略仍是丢弃；nft 升级改变列表格式也会显示为改动），但改动后的规则未经核实，无法确认没有直连`。`tests/netns-check.py` 在真实内核上核对了这几种情形（见“测试”）。
- `check` 不等锁：另一个 `xq-proxyctl`（`on`、`off`、`status`、`boot-off` 或另一个 `check`）持锁时，立即以 4 返回，不读状态、不运行任何命令。偶尔一次 4 不算失败；连续多次 4 说明有命令卡住或一直在开关，定时任务应当告警。
- OFF 时 `check` 也运行完整的 `status`（只读，不发默认 DNS 探测，也不以核心账号运行任何东西），所以 3 不表示 OFF 干净：第二种结果行时要看上文的 `检查异常：` 和 `开机复位：` 行（只有启动复位单元的问题时，上文只有后者）。
- 1 不区分问题的种类。与 `on` 不同，下次开机复位单元未启用时 `check` 是 1：`status` 返回 1，而 `on` 不因它失败。
- 检查没有完成时，stderr 照常打印完整报错，journal 的记录与其他命令相同（普通账号执行时不记），但不附恢复提示；stdout 的最后一行是 `检查结果：2（未能完成检查：<原因>；不能确认没有直连）`，例如普通账号执行时为 `检查结果：2（未能完成检查：需要 root 权限，请用 sudo 执行；不能确认没有直连）`。被 Ctrl-C、`SIGTERM` 或超时杀掉时没有结果行：调用者没有读到 `检查结果：` 行时应按 2 处理。
- 0–4 的含义是本修订定义的。VPS 方案的 `xq-user-proxyctl check` 通过时无输出、返回 0，其余都是非零，没有区分“不会直连”和“无法确认”。`proxy.bash` 没有对应的函数，`check` 要 `sudo`。只报告的定时检查（方案对比“可选”一项）没有做。

### 上游探测（第 18 条）

ON、配置完整而默认 DNS 探测失败时，`status`（以及 `check` 和 `on` 结尾的 `status`）再以核心账号 `xq-proxy` 的身份发出干净 ON 前预检用的同一个 DoH 查询（`DOH_PROBE`：经 Karing 无认证 SOCKS5 连接 `1.1.1.1:443`，与 `cloudflare-dns.com` 完成校验证书的 TLS，`POST /dns-query`）：绕过核心，经物理网卡直达 Karing，用来分清故障在 Karing 或节点，还是在 WSL 内的核心：

```text
默认 DNS 连通性：10.255.255.254: timed out
配置完整，但默认 DNS 探测失败；请检查上游和服务日志。
上游 DoH 探测（以 xq-proxy 身份绕过核心，经 Karing 直接发出）：经 Karing 与 cloudflare-dns.com（1.1.1.1:443） 的 TLS 失败（节点不可用、订阅失效或被拦截）：ConnectionResetError: [Errno 104] Connection reset by peer（用时 2.3 秒）
判断：经 Karing 的 TLS 失败：故障多半在 Karing 当前的节点或订阅（节点不可用、订阅失效或被拦截），而不是 WSL 内的代理核心
```

- 只与真的发出了查询的默认 DNS 探测对照。没有发出（resolver 读不出，或只剩 IPv6）时为 `上游 DoH 探测（…）：未进行（默认 DNS 探测没有发出查询，无法对照）`。
- 只在本功能自己的规则拦不住它时探测：ON 时防直连规则已核实（同 `check`）或整张表缺失，否则为 `未探测：本机防直连规则未经核实，探测可能被它拦下`；OFF 时（只有 `--upstream`）没有加载本功能的规则，否则为 `未探测：OFF 状态仍加载着防直连规则或无法核实，探测可能被它拦下`。另外要求内核把这个账号（按它现在的 UID）发往 Karing `4066` 的 TCP 从网关所在的物理网卡（ON 时为记录中的，OFF 时为当前的）、主表发出（`ip route get … uid <UID>`），否则为 `未探测：核心账号 xq-proxy（UID 999）到 Karing … 的选路不是直连：…`：探测从不经过可能出故障的核心。
- 限时与默认 DNS 探测相同，4 秒（干净 ON 的预检仍是 8 秒），并打印用时：上游在这个时间里答不上来，就按失败的那一阶段判断，不归咎于核心。探测进程另有 10 秒宽限，到时没有结束为 `以 xq-proxy 身份运行探测失败（14 秒内没有完成）：无法判断上游`。
- 失败按阶段判断，`判断：` 一行都指向 Karing 或节点：Karing 没有响应（未运行，或端口 `4066` 不通）、端口上不是无认证的 SOCKS5、Karing 没有接受到 DoH 服务器的代理连接、经 Karing 的 TLS 失败、连上了 DoH 服务器却没有 DNS 应答。
- 上游正常时，再做一次默认 DNS 探测（同样 4 秒），打印 `默认 DNS 复测：…` 和判断：复测成功为 `复测时默认 DNS 已恢复：首次查询多半因上游慢或核心刚启动而超时；稍后执行 xq_proxystatus 复查`；复测仍失败、且核心在第一次探测之前和复测之后都是同一个 `active` 的 MainPID 时，判断故障多半在 WSL 内，即核心（sing-box）或它的 DNS 接管（包括其他程序的 nft 规则），建议 `sudo systemctl restart xq-proxy.service`：重启经过 `prepare`、`attach`，与崩溃后的自动重启相同，防直连规则保持，重启期间断网而不直连，已有的代理连接会断开；`xq_proxyon` 不会重启仍在运行、各项检查都通过的核心。MainPID 变了或读不出、复测没有发出查询时不下判断，建议稍后复查。
- 退出码不变（默认 DNS 探测失败就是 1）。journal 仍是一条 WARNING，带上上游探测和复测的结果：`default DNS health probe failed: <默认探测>; upstream DoH probe as xq-proxy: <上游探测>；默认 DNS 复测：<结果>`（没有复测时没有最后一段）。
- 额外耗时只在失败的路径上：通常最多 8 秒（上游 4 秒，上游正常时再复测 4 秒），最坏 18 秒；健康的 ON 只多一次 `systemctl show`。
- `sudo xq-proxyctl status --upstream`：不论其他结果都单独探测一次（ON 或 OFF；OFF 时用当前网关，即 ON 会用的 Karing），限时 8 秒，与干净 ON 的预检相同，只报告结果、不下判断，探测不成功时返回 1。默认 DNS 探测失败、已经自动探测过时不再重复。`xq_proxystatus` 不支持这个参数。
- 局限：Karing 自己把 `1.1.1.1` 设为直连时，节点已死这项探测仍会成功（与干净 ON 的预检相同，见“已知限制”）；探测发的是不带 ALPN 的 HTTP/1.0 `POST`，与核心的请求（经 ALPN 协商 HTTP 版本）不完全相同，只接受其中一种的 DoH 服务会让两者结果不同；它只说明上游这条路，不说明核心的配置。`判断：` 只按失败的阶段给出，有两种本机原因也会被指向 Karing 或节点：WSL 的系统时间不准时 TLS 一步报证书错误（`certificate is not yet valid`、`certificate has expired`，上游一行带原始错误，用 `date` 与 Windows 时间核对）；本机其他程序的防火墙规则拦下核心账号到 `4066` 的连接时为 Karing 没有响应。

### 其他

- 控制器（第 20 条后续）：OFF 状态报告名为 `xq-tun` 的接口挡住开启（修订 D 加入），只在核心确定已停止（`inactive`、`failed`）时；systemd 查询失败或核心正在启动、停止时不再报，那个接口可能就是核心自己的 TUN。
- 普通用户执行时的提示和用法提示加上 `check` 与 `--upstream`：`需要 root 权限：请用 sudo 执行（sudo /usr/local/sbin/xq-proxyctl on|off|status|check）…`、`Usage: xq-proxyctl on|off|status [--local|--upstream|--quick|--fingerprint]|check|fingerprint`。
- `tests/netns-check.py` 新增一组（rootless 也运行）：`check()` 对真实内核列出的规则的判定，见“测试”。

部署（建议的顺序，用户在自己的终端执行；不要在依赖本机网络的会话里执行）：

```bash
cd <仓库>/WIKI/WSL_TUN && sha256sum -c SHA256SUMS                       # 只读
xq_proxyoff && xq_proxystatus                                            # 应为已关闭，没有“检查异常”行
cd scripts/xq-proxy
sudo python3 -I upgrade.py --check      # 只读：应只替换控制器（51cacb56… → b326a0d8…），不需要 daemon-reload
sudo python3 -I upgrade.py --install
python3 -I -B tests/host-accept.py --expect off
sudo xq-proxyctl check; echo "exit $?"                 # 应为 3：检查结果：3（代理为 OFF：不经代理，按设计直连）
sudo xq-proxyctl status --upstream; echo "exit $?"     # OFF 时也可以：应为 0，上游 DoH 探测成功并带用时
xq_proxyon && xq_proxystatus
python3 -I -B tests/host-accept.py --expect on
sudo xq-proxyctl check; echo "exit $?"                 # 应为 0：检查结果：0（已开启，配置完整，默认 DNS 正常）
sudo xq-proxyctl status --upstream; echo "exit $?"     # 应为 0
```

之后照 `upgrade.py` 打印的验收步骤做 ON 状态下的冷启动，应记 `boot-off completed: … controller b326a0d8d087`。默认 DNS 探测失败时的上游判断只能在故障出现时观察（例如在 Karing 中暂时停用当前节点，再执行 `xq_proxystatus`），不是验收的必需步骤。

## 2026-12-09 修订 D

出自 [TUN 方案对比](../../../TUN方案对比.md) WSL 清单第 17、22、23 条和第 20 条中的三项（改受管文件），以及第 11、12、16、19、21 条和第 20 条中的邻居条目一项（只改工具、测试和文档）。2026-12-09 19:06 由用户在 `workpcchris` 原地部署并通过 OFF/ON、`SIGHUP` 与冷启动 `boot-off` 验收（见[部署记录](../../WSL-全流量代理部署记录.md)）。

受管文件（`upgrade.py --install` 替换控制器和 `xq-proxy.service`，需要 `daemon-reload`）：

- `xq-proxy.service`（第 17 条）：`StandardInput=file:/etc/xq-proxy/sing-box.json`，`ExecStart=/usr/bin/sing-box run -c stdin`。sing-box 只在启动时从标准输入读一次配置；`systemctl kill -s HUP xq-proxy.service` 或 `kill -HUP` 让它重载时，它读不到配置，journal 记 `reload service: decode config at stdin`，原实例照常运行，TUN 和 `attach` 附加的路由都不动。修订 C 及以前的单元从配置路径重载、重建 TUN，路由不会回来，WSL 断网到下次重启核心。不用 `/dev/stdin`：sing-box 会重新打开它、照样重载。systemd 以 root 打开配置文件、把它作为标准输入交给 `User=xq-proxy` 的核心（systemd 236 起支持 `file:`，本机 255；2026-12-09 用 `User=nobody` 的临时单元读一个 0600 的文件核对过，所以核心账号能不能读这个文件不再要紧）；`ExecStartPre` 的 `prepare` 不读标准输入，`attach` 对磁盘上配置的核对不变。2026-12-09 部署后在真实 `xq-proxy.service` 上执行 `systemctl kill -s HUP xq-proxy.service` 实测确认（`MainPID 94202` 不变，紧接着 `host-accept.py --expect on` 22 条 PASS）。
- 控制器（第 22 条）：干净 ON 前的 `DOH_PROBE` 改发 `POST /dns-query`（`Content-Type: application/dns-message`、`Content-Length`），与核心一致；修订 C 及以前发 `GET`，只收 `POST` 的 DoH 端点会把能用的上游报为失败。2026-12-09 经 Karing 对真实上游跑过一次新的探测，退出 0、约 0.8 秒。修订 E 起 `status` 在默认 DNS 探测失败时也以核心账号运行它（见“2026-12-10 修订 E”）。
- 控制器（第 23 条）：读核心配置时拒绝同一对象中重复的键。Python 只留最后一个、sing-box 会合并对象，两边读到的不是同一份配置。`prepare` 拒绝启动核心，`status` 报 `代理核心配置偏离预期（对象中有重复的键 'route'）`。
- 控制器（第 20 条，OFF 状态）：只是列不出规则、路由或映射时，首行为 `OFF，但无法核实是否还有残留`，建议先查明原因再复查，不再说“存在残留配置”、建议 `xq_proxyoff`；OFF 的 journal 相应记 `off completed: could not verify that nothing is left (…)`。没有核心而已有名为 `xq-tun` 的接口时（干净 ON 会因此拒绝），报 `检查异常：…xq_proxyon 会因此拒绝启用`，首行为 `OFF，但开启会被拒绝`；`xq_proxyoff` 不删它（修订 E 起只在核心确定已停止时这样报告）。`--quick` 在 OFF 时只把指向 `xq-tun` 或表 `20260` 的选路算作失败，VPN、Tailscale 等别人的路由只打印 `提示：…不算本功能的残留`。

工具、测试和文档（不安装）：

- `upgrade.py --list`（第 16 条）：首次安装备份按 `mkdtemp` 的名称（8 位小写字母、数字和下划线）识别，2026-11-14 那份真实备份不再报“无法核验”；`install.py` 在最后的开机自启检查之后才写下完成标记 `completed`，`--list` 据此报“首次安装完成”或“首次安装中断（未全部完成）”，没有这一项的旧记录按开机复位单元和 `.bashrc` 推断并注明。新增 `--list` 的测试：`mkdtemp` 名称、停在最后一步的安装、旧记录、不一致的记录、`.bashrc` 副本异常、两份升级备份。
- `tests/netns-check.py`（第 12、19 条和第 20 条一项）：命名空间按 `(st_dev, st_ino)` 比较，不再比较整个 `stat` 结果；`source_route` 组（root）另以应用 UID 设置 LSRR、SSRR，并分开报告 `setsockopt` 阶段和发送阶段的拒绝（见“防直连规则”的源路由一段）；核心或 TUN 丢失的一组断言被拒绝的绑定物理网卡的 SYN 没有在上联网卡留下邻居条目，并以删除防直连规则表作对照（对照组留下 `INCOMPLETE` 条目）。
- 文档（第 21 条）：本文中仍指 2026-11-28 修订的“本修订”都写明了版本；开启步骤补上 DoH 预检、`xq-tun` 占用、先校验再写和启动次数上限的变化；journal 示例、验收步骤编号和 `xq_proxystatus` 的参数说明改为现状。测试需要 Python 3.11 以上（第 11 条，见“测试”）。

部署（建议的顺序，用户在自己的终端执行；不要在依赖本机网络的会话里执行，OFF 期间经代理的连接会断开。2026-12-09 19:06 在 `workpcchris` 执行时，`xq_proxystatus` 和 `journalctl -u` 没有执行，`host-accept.py --expect on` 只在 `SIGHUP` 之后运行一次，见部署记录的本机实录）：

```bash
cd <仓库>/WIKI/WSL_TUN && sha256sum -c SHA256SUMS                       # 只读
xq_proxyoff && xq_proxystatus                                            # 应为已关闭，没有“检查异常”行
cd scripts/xq-proxy
sudo python3 -I upgrade.py --check      # 只读：应替换控制器（072373a8… → 51cacb56…）和 xq-proxy.service（a8eeb9fe… → db2771ef…），需要 daemon-reload
sudo python3 -I upgrade.py --install
python3 -I -B tests/host-accept.py --expect off
xq_proxyon && xq_proxystatus
python3 -I -B tests/host-accept.py --expect on
systemctl show -p MainPID --value xq-proxy.service    # 记下 PID
sudo systemctl kill -s HUP xq-proxy.service           # 可选：核对第 17 条
systemctl show -p MainPID --value xq-proxy.service    # PID 应不变
sudo journalctl -u xq-proxy.service -n 20 --no-pager  # 应有 reload service: decode config at stdin
xq_proxystatus                                        # 仍应返回 0，默认 DNS 探测成功
```

之后照 `upgrade.py` 打印的验收步骤做 ON 状态下的冷启动（`proxy.bash` 不变，没有 `source ~/.bashrc` 一步），`boot-off completed: … controller 51cacb56db50`（`workpcchris` 19:09 冷启动已核对通过）。

## 2026-12-09 修订 C

出自 [TUN 方案对比](../../../TUN方案对比.md) WSL 清单第 13、14、15 条和第 20 条中的两项，以及用户 2026-12-09 的取舍（原话见方案对比）。只有控制器是受管文件中改动的一个；`upgrade.py` 和 `tests/host-accept.py` 不安装，用仓库中的版本运行。

- 控制器（第 13 条）：`state.json` 无法读取、被改名留存之后，恢复记录不写核心 UID（`18401` 的规则按形状归属）。修订 B 的 OFF 因此不换停止形态的防直连规则，删除 DNS 映射期间 `dns_nat_output` 仍为新查询建立映射，查询多时删不完、返回 1，规则、路由和防直连规则表都留下。修订 C 的 `stop_translation()`：记录完整时照旧载入停止形态；记录被改名留存时取 `xq-proxy` 账号的 UID，只用于这次载入的规则，不写进记录，journal 记 `off over a state record set aside: shutdown-stage guard loaded for the xq-proxy account (uid N, not recorded)`；账号不存在或记录里没有网关时，只删除 `dns_nat_output` 链并再列一次确认，journal 记 `off over a state record set aside (no xq-proxy account | no gateway on record): DNS rewrite chain dns_nat_output removed, the rest of the loaded guard kept`，删不掉就停在那里并保留规则表。
- 控制器（第 20 条）：`state.json` 不是普通文件时先改名再放入恢复记录；两步之间被中断（Ctrl-C、SIGTERM）时，`finally` 补完恢复记录，不再只删掉临时文件。
- `upgrade.py`（第 14 条）：`rolling-back`、`rollback-failed`、`restore-failed` 三种未收尾的记录，只要还能回滚，就挡住 `--check` 和 `--install`，没有文件要替换时也一样，并给出 `--rollback <备份>`。`--rollback` 从干净的 OFF 放回其余文件，需要时 `daemon-reload`，再逐个核对备份中每个文件的 sha256、权限和属主，以及两个单元 `NeedDaemonReload=no`；全部通过并写下清单之后，结果才改为 `rolled-back`，原来的结果记进 `history`。文件都已在原位、systemd 也已重新载入时（例如照旧提示手工执行过 `daemon-reload`），它只核对并收尾，不再直接说“已是备份中的版本，无需回滚”。清单写不下时返回 1，记录保持未收尾，排除原因后再执行一次。`--install` 失败后的自动恢复做同样的核对：`daemon-reload` 退出 0 却没有载入时记 `restore-failed`（修订 B 记 `restored`）。恢复没有完成时的提示不再建议手工 `daemon-reload`，改为给出 `--rollback`。之后被其他升级或手工改成别的内容的记录不能再回滚，只列为“不能再回滚的失败记录……它不挡升级”，之后通过核验的升级在它的清单中写下 `superseded_by`；有能回滚的未收尾记录时，拒绝回滚其他备份。`--list` 写明记录如何收尾，例如 `rolled-back — 已回滚（此前为 rollback-failed，经 --rollback 核对后收尾）`。
- `tests/host-accept.py`（第 15 条）：绑定 `eth0` 的 TCP 只在有两项与耗时无关的证据时记 PASS：套接字错误队列中是本机地址发来的 ICMP 3/13（或没有 ICMP 的 `EPERM`、`EACCES`，只有本机丢弃或 `prohibit` 路由给出），并且探测前后 `eth0` 上都没有 `1.1.1.1` 的邻居条目。新出现邻居条目，或 ICMP 来自别的主机，记 FAIL；读不到邻居表、原来就有条目、超时而没有新条目等证据不足的情形记 UNVERIFIED。耗时只作提示，约 3 秒时注明“像 ARP 无人应答”。用法错误的退出码由 2 改为 3，不再与“没有 FAIL、有 UNVERIFIED”相同。

“修好后能继续升级”的验收：

- 第 13 条：离线测试中，从改名留存的记录执行的 OFF 收敛之后，`upgrade.py` 自己的 `off_residue()` 读同一台模拟机器得到干净的 OFF，`status` 退出 0，ON 成功；`tests/test_upgrade.py` 中，收敛后的记录和留存的原文件让 `--check` 通过、`--install` 完成，OFF 没有完成（仍是恢复记录）时拒绝，且不改动任何东西。
- 第 14 条：离线测试覆盖完整过程：失败记录挡住 `--check` 和 `--install` → `--rollback` 放回并核对 → 记录收尾为 `rolled-back` → `--check` 返回 0 → `--install` 完成。演练了 `rollback-failed`、`restore-failed`（含 `daemon-reload` 退出 0 却没有载入）、文件和 systemd 都已恢复（手工 `daemon-reload` 前后）、清单写不下、回滚期间文件被改，以及 ON 时的提示顺序（OFF → `--rollback` → `--check` → `--install`）。
- 宿主上验证了成功路径：2026-12-09 部署后 `--check`、`--install`、OFF/ON 验收和冷启动 `boot-off` 都通过（见部署记录）；失败记录的收尾和损坏状态下的 OFF 只由测试覆盖。

## 文件

| 文件 | 作用 | 安装位置 |
| --- | --- | --- |
| [install.py](install.py) | 首次安装器；`--check` 为只读前置检查，检查和安装都需 `sudo`；安装后保持 OFF；发现已有部署的任何痕迹即拒绝。见“首次安装器” | 不安装，在本目录原地运行 |
| [upgrade.py](upgrade.py) | 已有安装的原地升级：`--check` 只读检查计划；`--list` 只读盘点升级备份与首次安装备份；`--install` 在干净的 OFF 下备份并原子替换四个受管文件，失败自动恢复；`--rollback` 放回备份。见“升级已有安装” | 不安装，在本目录原地运行；备份在 `/var/backups/xq-proxy-before-upgrade-<UTC>-<8 位十六进制>/` |
| [download-core.py](download-core.py) | 通过指定 Karing 代理下载 sing-box `1.14.4` amd64 包，校验 SHA256 与包信息；不安装 | 下载到 `~/.cache/xq-proxy-deploy/` |
| [xq-proxyctl](xq-proxyctl) | root 控制器：`on`、`off`、`status`、`check`（修订 E），以及只供 systemd 调用的 `prepare`、`attach`、`boot-off` | `/usr/local/sbin/xq-proxyctl`，0755 root:root |
| [xq-proxy.service](xq-proxy.service) | 以 `xq-proxy` 用户运行 sing-box，只给 `CAP_NET_ADMIN`、`CAP_NET_RAW`、`CAP_NET_BIND_SERVICE`；启动前由 `prepare` 记下这次启动，启动后由 `attach` 核对记录、附加路由并等待 DNS 入口 `127.0.0.1:40` | `/etc/systemd/system/`，不单独开机启动 |
| [xq-proxy-boot.service](xq-proxy-boot.service) | 每次发行版启动执行一次 `boot-off`，默认恢复 OFF | `/etc/systemd/system/`，安装器只启用这一项 |
| [proxy.bash](proxy.bash) | `xq_proxyon`、`xq_proxyoff`、`xq_proxystatus` | `~/.config/xq/proxy.bash`，0644，归该账号，由 `.bashrc` 加载 |
| [check-udp.py](check-udp.py) | 普通 UDP 的 STUN 出口诊断；不修改网络 | 不安装 |
| [test_dns_reliability.py](test_dns_reliability.py) | 控制器离线回归测试：临时文件和模拟命令层，无需 root、不联网 | 不安装 |
| [tests/netns-check.py](tests/netns-check.py) | 数据包与路由级测试：只在新建的一次性网络命名空间中运行；root 运行全部组，rootless 运行不需要第二个真实 UID 的组 | 不安装 |
| [tests/test_upgrade.py](tests/test_upgrade.py) | `upgrade.py` 的离线演练（临时根目录、模拟宿主）；`--netns` 在新建的网络命名空间中对真实的 ip、nft、conntrack 演练 | 不安装 |
| [tests/test_install.py](tests/test_install.py) | `install.py` 写入的离线演练：在临时目录树中重放同账号进程的符号链接竞态 | 不安装 |
| [tests/test_proxy_bash.py](tests/test_proxy_bash.py) | `proxy.bash` 的离线测试（2026-11-28 新增）：在空环境的 bash 中载入它，`sudo` 和 `curl` 换成替身，不运行控制器、不联网 | 不安装 |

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
sudo /usr/local/sbin/xq-proxyctl check               # 修订 E：退出码 0–4 和一行结果，见“2026-12-10 修订 E”
sudo /usr/local/sbin/xq-proxyctl status --upstream   # 修订 E：另外以核心账号经 Karing 探测上游
```

完整关闭必须使用 `off`。单独停止核心会留下防直连规则和常驻黑洞路由，普通程序不会自动恢复公网直连。`xq-proxy-boot.service` 使用 `boot-off`，每次发行版启动时恢复 OFF；它不会自动开启上次的 ON 状态，系统已在运行时被再次启动也不会改动代理（见“ON 与 OFF 的顺序”）。

三个命令最后都输出状态。退出码（`check` 见表末和“2026-12-10 修订 E”）：

| 命令 | 0 | 1 |
| --- | --- | --- |
| `status` | ON 且配置完整、默认 DNS 探测成功（`--local` 省略该探测；修订 E 的 `--upstream` 另要求上游 DoH 探测成功），且 `xq-proxy-boot.service` 已启用；或 OFF 且没有本功能残留、zone `20262` 中也没有会让 ON 拒绝的连接，且 `xq-proxy-boot.service` 已启用 | 其他一切：配置异常、开启尚未完成、残留、systemd 查询失败、下次开机复位单元未启用/异常、zone 中别人的连接、DNS 探测失败、控制器出错 |
| `on` | 之后的 `status` 配置完整且默认 DNS 探测成功（`xq-proxy-boot.service` 告警只打印诊断，不阻断当次开启） | 被拒绝、出错，或配置/DNS 探测失败 |
| `off`、`boot-off` | 本功能已清理干净（只剩 zone 中别人的连接或无法列出时也是 0，并打印警告行；不查询或停止 `xq-proxy-boot.service`） | 出错，或仍有本功能的残留；`boot-off` 在系统已运行时拒绝 |
| `check`（修订 E） | ON，`status` 返回 0，且防直连规则为完整形态 | ON，防直连规则已核实，但有别的问题（不会直连）；另有 2（不能确认没有直连）、3（OFF）、4（控制锁被占用，跳过） |

`xq_proxyon` 和 `xq_proxyoff` 只有在控制器返回 0 时才清理旧代理变量并查询出口 IP，控制器失败时返回 1。`xq_proxyon` 打印 `公网出口 IP：…`（2026-12-04 修订 A 起，两个公网查询站点暂时无应答只打印提示，返回码以控制器为准）。`xq_proxyoff` 打印 `直连出口 IP：…`，OFF 成功后总是返回 0：两个查询站点都不可达时只在 stderr 打印 `直连出口 IP：获取失败，代理已关闭；原网络可能不通，或这两个查询站点直连不可达。`（2026-11-14 版的 `proxy.bash` 这时打印 `公网出口 IP：获取失败…` 并返回 1）。`xq_proxystatus` 支持无参完整检查、`--local`（`sudo` 本机完整核对，不发外网 DNS 探测包）、`--quick`（普通用户免密码快速核对运行期标记、systemd 单元、策略路由/路由表与内核选路，首行明确声明未核查 `nft`、`conntrack` 与 root 状态记录）及 `--fingerprint`（普通用户免密码查看 5 个受管/核心文件的 12 位 SHA256 指纹）；传入其他参数时打印 `用法：xq_proxystatus [--local|--quick|--fingerprint]` 并返回 2。`xq_proxyon`、`xq_proxyoff` 带参数时返回 2，不调用控制器。需要 root 的 `status`/`status --local`/`status --upstream` 取控制锁，另一个 `on`/`off` 正在执行时最多等 60 秒；`check` 不等，锁被占用时立即返回 4。`check` 和 `status --upstream` 没有对应的 `proxy.bash` 函数，用 `sudo xq-proxyctl …`。

`proxy.bash` 由 `.bashrc` 载入：替换之后，只有新开的 Bash 终端或执行过 `source ~/.bashrc` 的终端才用新函数，之前打开的终端仍是旧版 `xq_proxy*` 函数。

普通用户直接运行需要 root 的控制器子命令（如 `on`、`off`、`status`、`status --local`）时，在读取任何东西之前只打印一行并返回 1（修订 E 的 `check` 返回 2，并在 stdout 另打印一行结果），不读状态目录、不写 journal（`fingerprint`、`status --fingerprint` 与 `status --quick` 允许普通用户只读执行，同样不碰状态目录、控制锁与 journal）：

```text
$ /usr/local/sbin/xq-proxyctl status
xq-proxy: 需要 root 权限：请用 sudo 执行（sudo /usr/local/sbin/xq-proxyctl on|off|status|check），或在 Bash 中使用 xq_proxyon、xq_proxyoff、xq_proxystatus
```

2026-11-14、2026-11-15 版本此时打印 `Use sudo …` 后跟 `PermissionError` 回溯，并在 journal 留下 `controller failed`（2026-11-27 在原机器上对 2026-11-14 版本核对，2026-11-15 版本的代码同样如此）。

以 root 运行时，每个命令（包括 systemd 调用的 `prepare`、`attach` 和 `boot-off`）在用法检查之后、读取或改动任何东西之前，先核对 PID 1 是 systemd，且控制器与 PID 1 在同一个网络命名空间（比较 `/proc/self/ns/net` 和 `/proc/1/ns/net` 的设备号与 inode）。不满足时只打印一行，journal 记 WARNING `controller refused: …`，退出码 1，不附带恢复提示：

```text
xq-proxy: 当前不在宿主（PID 1）的网络命名空间中：这里的规则和路由不是开关和记录所描述的；拒绝执行
```

另两种是 `PID 1 不是 systemd（看到的不是本发行版的系统）；拒绝执行` 和 `无法核对 PID 1 和网络命名空间（…）；拒绝执行`。2026-11-27 及更早的控制器没有这项检查：在别的网络命名空间里（例如 `ip netns exec`、`unshare --net`）照样执行，读写的是宿主的开关和状态，改动的却是那个命名空间的规则和路由；宿主仍失败关闭，`status` 会列出残留。

## DNS 接管

旧实现开启代理时把 `/etc/resolv.conf` 写成 TUN DNS `172.30.255.2`，但 WSL 新建会话可能将其重新链接到 WSL DNS（如 `10.255.255.254`）。后者走 loopback，命中防直连规则中“非 TUN DNS 拒绝”一条，于是核心仍运行、网站却无法解析。这就是原机器 2026-11-14 的断网原因。

当前版本保留 WSL 自动 DNS 和原 resolver 链接：attach 和核心重启不再写该文件，ON/OFF 也不改动它（修订 E 及以前只在迁移旧版 TUN resolver 时写它，修订 F 起从不写），ON 前后它保持 WSL 原样。原机器在 2026-11-14 版本 ON 期间三次由 WSL 重新创建了 `/etc/resolv.conf` 链接（2026-11-27 16:22:59、20:41:19，以及 2026-11-28 升级之前的 02:17:57，都仍指向 `/mnt/wsl/resolv.conf`），第一次之后 16:23:40 的 `status` 仍为健康（依据链接的修改时间和当时的 `status` 输出）；2026-11-28 发行版重启时 WSL 又在 03:18:57 重建了一次。2026-11-27 修订的 ON 没有改动它：02:18:44 的 ON 之后链接时间仍是 02:17:57，03:19:54 和 03:20:15 的 ON 之后仍是 03:18:57。ON 时：

1. `inet xq_proxy` 表的 `dns_zone_output` 链（`raw` 优先级，早于连接跟踪）先丢弃源为 `127.0.0.1:40`、socket 却不属于核心 UID 的 TCP/UDP 包，再把入口发出的其余包放入专用 conntrack zone `20262`；核心 UID 的包到此返回；其余所有 IPv4 TCP/UDP 53 的包，包括内核替已关闭 socket 发出、没有 socket 属主的收尾包，都放入 zone `20262`；非核心 socket 直接访问 `127.0.0.1:40` 的也放入该 zone。
2. `dns_nat_output` 链只处理 zone `20262` 中非核心连接的原方向：设置标记位 `0x02000000`，目的端口 53 的 DNAT 到 `127.0.0.1:40`（直接访问入口的只设标记）。
3. sing-box 的 `dns-in` 入站（`direct`，TCP/UDP，只监听 `127.0.0.1:40`）把查询交给 DNS 模块，经 Karing SOCKS5 向 `1.1.1.1:443`（TLS 名称 `cloudflare-dns.com`）发起 DoH，策略为 `ipv4_only`。
4. 回复经反向 NAT 还原为原 DNS 服务器地址，应用看到的仍是 resolver 中那个服务器的回答。`output` 链在拒绝不经 TUN 的 53 端口流量之前，先单独放行本功能识别的 DNS 回复（经 `lo`、源为 `127.0.0.1:40`、在 zone `20262` 中、带本功能标记、应答方向），兼容客户端源端口为 53 的情况。
5. 没有被改写、却进入 TUN 的端口 53 查询由 TUN 入站继续接管（`hijack-dns`，经代理 DoH 应答）：核心 UID 自己的查询（策略规则 `18388`、`18389` 排在 `18401` 之前），防直连规则表丢失时由这两条规则送进 TUN 的查询，以及其他网络命名空间发往 TUN 子网（例如 `172.30.255.2`）的查询。2026-11-28 修订起其余转发的流量不再进入 TUN。`172.30.255.2` 只作为 TUN 内地址（修订 F 起控制器不再用它识别旧版残留，只有 `install.py` 和 `upgrade.py` 还这样识别）。

专用核心 UID 不参与应用 DNS 改写，也没有任意直连权限：它的 socket 只能到达 Karing，私网地址也不例外。IPv6 DNS 不接管：本机发出的 IPv6 TCP/UDP 53 由策略规则 `18388`、`18389` 直接判为不可达（`ENETUNREACH`，绑定了设备的也一样），防直连规则第 2 条另外拒绝一切不经 TUN 的 53 端口包。IPv6 只有私网范围按主表直连，其余不可达；`xq-tun` 上的 IPv6 关闭。核心未运行或入口没有监听时，应用 DNS 立即失败：内核替缺少的监听发出的 RST 和 ICMP 端口不可达没有 socket 属主，不被第一条丢弃，TCP 和 UDP 查询都马上被拒绝，不会等到超时，也不会回落到 WSL 原 DNS（TUN 不在时，发往非本机地址的查询在路由这一步就止于黑洞，`EINVAL`）。只存在于 Windows hosts 文件或内网 DNS 的名称在 ON 时不能解析；发往 systemd-resolved stub `127.0.0.53` 的查询同样被接管（见“已知限制”）。

### 策略规则 18388/18389

2026-11-28 修订让私网地址直连，DNS 却仍要全部接管：发往局域网 resolver、Windows 宿主和 `10.255.255.254` 的查询都改写到入口，经代理 DoH 应答。为此在私网规则之前加了两条规则，把本机发出的 UDP 和 TCP 53 送进表 `20260`（TUN，TUN 不在时为黑洞）；IPv6 的同名规则直接判为不可达。它们在两种情况下起作用：

- 防直连规则在时，它们让发往私网 resolver 的 DNS 能用。`output` 钩子的出口设备在 nat 链为改写后的包重新选路之前就已确定，所以防直连规则按查询原来那条路由的设备判断改写后的查询，只有路由进 TUN 的查询能通过（第 4 条）。如果按私网规则查主表，发往私网 resolver 的查询照样被改写到 `127.0.0.1:40`，随后被第 13 条拒绝（`127.0.0.1` 不在 `lan_v4` 中）。`tests/netns-check.py` 的 `lan_direct` 组核对发往私网 resolver 的 DNS 由入口应答；审查时的实验删掉这两条规则后，查询照样被改写，随后被第 13 条拒绝（UDP `EPERM`，TCP `EHOSTUNREACH`），把它们移到私网规则之后的变异体也让 `lan_direct` 失败。
- 整张 `inet xq_proxy` 表丢失时，它们让 53 端口留在 TUN（由核心应答）或黑洞（`EINVAL`），发往局域网 resolver 的 DNS 不会直连。`10.255.255.254` 是本机地址，查询走 local 表，仍由 WSL 应答（见“nftables 规则集被整体清空”）。

只接管 53 端口：mDNS、LLMNR、NetBIOS，以及发往局域网或 Windows 一侧 resolver 的 DoT、DoH 都是私网流量，直连。规则带端口条件，但内核只在存在不带 `iif lo` 的端口或协议规则时才在反向路径检查中解析端口；本功能的规则都带 `iif lo`，所以从 53 端口来的包仍按私网规则核对。回包则不同，见“已知限制”中源端口 53 的一条。

### 特权入口 127.0.0.1:40

2026-11-14、2026-11-15 版本的入口 `127.0.0.1:1053` 是非特权端口：核心停止或重启的间隙，同机任何用户都能监听它，收到所有 UID 被改写的 DNS。现在的入口 40 是特权端口：

- `xq-proxy.service` 的 `AmbientCapabilities` 和 `CapabilityBoundingSet` 都含 `CAP_NET_BIND_SERVICE`，核心能绑定它，其他 UID 没有这项能力。40 是 IANA 未分配的端口，常见的 `ip_unprivileged_port_start` 调整（80、53）之下仍是特权端口，`bindresvport()` 只在 512–1023 中选取。
- `net.ipv4.ip_unprivileged_port_start` 必须大于 40（内核默认 1024），否则报 `net.ipv4.ip_unprivileged_port_start 为 <值>：普通用户可以绑定 DNS 入口 127.0.0.1:40，无法保证入口只属于代理核心；…`。从 OFF 开启（干净或带残留）时不满足就拒绝；已有 ON 标记时只由 `status` 报告，不拒绝重复 ON——拒绝只会让重新启动的核心拿不回自己的入口。
- 控制器用 `systemctl show` 读取 systemd 已加载的 `xq-proxy.service`：两个能力集合都必须含 `cap_net_bind_service`，否则任何 ON 都拒绝，提示 `请安装本版本的服务单元并执行 systemctl daemon-reload`。只换控制器、不换单元时就是这种情况。2026-11-28 修订还要求已加载的单元以特权（`+`，`systemctl show` 显示为 `flags=privileged`）执行 `/usr/local/sbin/xq-proxyctl prepare` 和 `… attach`、两者都不允许失败（不带 `-` 前缀），并且 `NeedDaemonReload=no`；缺哪一项就报哪一项，例如 `xq-proxy.service 没有以特权（+）执行的 ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare`，结尾同样是这条提示。只有 `ExecStartPreEx`、`ExecStartPostEx` 属性显示 `+`，控制器只读这两项。

监听归属：控制器用 `ss -H -l -n -e -t -u sport = :40`（不带 `-p`）列出端口 40 上的全部 TCP/UDP socket，按固定列读出 socket 的 UID 和 inode，再扫描 `/proc/<pid>/fd` 找出持有这些 inode 的进程；`ss` 行尾的 cgroup 路径等由进程自己决定的文本一概不读。只有 `xq-proxy.service` 的 MainPID 是唯一持有者、且 UID 等于状态文件记录的核心 UID 时，socket 才算核心的。其余都是外来的：别的地址、IPv6 双栈通配绑定，以及本机没有任何进程持有的 socket（共享网络命名空间的另一个发行版的 socket，或只在消息中传递的 socket，显示为“看不到的进程”）。有外来监听时，`status` 报 `DNS 入口端口 40 上有不属于代理核心的监听：<协议> <地址> 由 <进程>（pid <N>）以 uid <N> 监听`，ON 以 `DNS 端口 40 已被其他进程占用，拒绝启用：…` 拒绝，`attach` 拒绝附加路由。

从 1053 迁移：2026-11-14、2026-11-15 版本的状态文件不记录 `dns_port`，它们产生的映射都指向 `127.0.0.1:1053`。修订 E 及以前的控制器读到这样的记录时报 `DNS 入口已改为 127.0.0.1:40，记录中的 DNS 映射仍可能指向旧入口 127.0.0.1:1053（任何用户都能监听的端口）；请执行 xq_proxyon 迁移`，下一次 ON 先装只阻断规则、删掉这些映射，再换入口并重启核心。修订 F 删掉了这条路：按 `upgrade.py` 的流程在干净的 OFF 下升级时没有映射需要迁移，第一次 ON 走干净路径、第一次存盘就记下 `dns_port=40`（2026-11-28 原机器即如此，状态文件 `dns_port` 为 40，journal 没有入口迁移的记录），迁移从没有在宿主上走过。在 ON 状态下手工替换 2026-11-14、2026-11-15 的控制器时的后果见“已知限制”。修订 F 仍在每份新记录中写 `dns_port=40`，回滚到更早的控制器时它们不会把记录当作待迁移；zone `20262` 中以 `127.0.0.1:1053` 为源或目的的连接仍算本功能的（见“conntrack 清理与 zone 归属”）。

### 按 glibc 的读法判断 resolver

ON 的 resolver 预检、`status` 和默认 DNS 探测都按 glibc 2.39 读 `/etc/resolv.conf`：关键字必须在行首；一行在 NUL 处结束；字段只以空格或制表符分隔；只取前 3 个 nameserver；IPv4 地址按整个字段解析（CRLF 文件的 CR 会使它作废），IPv6 地址可带 `%scope`；`options` 中以 `rotate` 开头的选项算作 rotate。glibc 打不开该文件（不存在、是目录、无权限、链接循环等）或没有接受任何 nameserver 时，查询默认的 `127.0.0.1`，ON 同样接管它。

ON 要求 glibc 会查询的 nameserver 中至少有一个 IPv4（IPv4 映射的 IPv6 地址按 IPv4 算），否则报 `默认 resolver 缺少 IPv4 DNS（IPv6 仍按策略阻断）`；可用的 IPv4 只排在第 3 个之后时，报 `默认 resolver 缺少 IPv4 DNS：glibc 只使用前 3 个 nameserver，它们都是被阻断的 IPv6，后面的 IPv4 不会被查询`。只影响效率的情况只在 `status` 中输出 `提示：` 行，见“检查”。`install.py` 和 `upgrade.py` 识别旧版 TUN resolver 时用宽松读法：带旧版管理标记，或任一 nameserver 为 `172.30.255.2`；修订 F 起控制器不再识别它（见下）。

### 旧版 TUN resolver（修订 F 起不再迁移）

2026-11-14 之前的控制器在 ON 时把 `/etc/resolv.conf` 写成带管理标记的 `nameserver 172.30.255.2`。修订 E 及以前的控制器把这样的文件当作旧版残留：ON 时的状态检查报 `仍残留旧版 TUN resolver；需要迁移回原 DNS`，ON 恢复一次已校验的原 resolver（首次 ON 保存的基线，或 WSL 原始的 `/mnt/wsl/resolv.conf`），OFF 也只在这种情况下恢复；两者都核实不了时报 `原 DNS 备份无效，且无法核实 WSL 原 DNS；保留保护规则，拒绝误恢复 TUN DNS`，防直连规则保留。

修订 F 删掉了这条路：控制器从不写 resolv.conf，也不识别旧版残留，这样的文件按普通 resolver 对待（首次 ON 接管其中的 IPv4 nameserver，`status` 不报，OFF 不碰它）。`install.py` 和 `upgrade.py` 仍然拒绝它，按指南安装或升级的机器上不会有；手工遇到时，先把 `/etc/resolv.conf` 恢复成 WSL 的链接（指向 `/mnt/wsl/resolv.conf`）再开关代理。首次 ON 仍把原 resolver 记为 `resolver_before`（没有代码读它，留着是为了记录的形状不变），并照旧拒绝悬空、循环或指向自身的链接：`当前 DNS 无法安全备份，拒绝开启代理…`。

## 防直连规则

防直连和 DNS 接管都在 `inet xq_proxy` 一张表里，由 `guard_text()` 按状态文件中的核心 UID、Windows 网关和物理网卡生成，每次先用 `nft --check -f -` 校验，再用 `nft -f -` 整表替换（已有同名表时，文本前加 `delete table inet xq_proxy`）。下面是用 runpy 载入本目录控制器（只定义常量和函数，不执行 `main()`）、以样例状态 UID `999`、网关 `172.21.32.1`、网卡 `eth0` 生成的完整形态，即 ON 交给 `nft` 的文本；`nft list` 的显示格式与此不同，其他机器代入自己记录的 UID、网关和网卡：

```bash
python3 -I -c "import runpy; g = runpy.run_path('xq-proxyctl', run_name='xq_doc'); print(g['guard_text']({'uid': 999, 'host': '172.21.32.1', 'interface': 'eth0'}, dns_active=True), end='')"
```

```text
table inet xq_proxy {
      set lan_v4 {
        type ipv4_addr; flags interval;
        elements = { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 224.0.0.0/4, 255.255.255.255/32 }
      }
      set lan_v6 {
        type ipv6_addr; flags interval;
        elements = { fc00::/7, fe80::/10, ff00::/8 }
      }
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
        meta nfproto ipv6 oifname "xq-tun" counter drop
        meta skuid 999 ip daddr 172.21.32.1 tcp dport 4066 counter accept
        meta skuid 999 ip daddr 172.21.32.1 meta l4proto udp counter accept
        exthdr rt exists counter reject with icmpx type admin-prohibited
        ip option lsrr exists counter reject with icmpx type admin-prohibited
        ip option ssrr exists counter reject with icmpx type admin-prohibited
        meta skuid != 999 ip daddr @lan_v4 counter accept
        meta skuid != 999 ip6 daddr @lan_v6 counter accept
        meta skuid != 999 counter reject with icmpx type admin-prohibited
        meta skuid 999 counter reject with icmpx type admin-prohibited
        oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 tcp dport 4066 counter accept
        oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 meta l4proto udp counter accept
        oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 meta l4proto icmp ct state related counter accept
        ip daddr @lan_v4 counter accept
        ip6 daddr @lan_v6 counter accept
        counter reject with icmpx type admin-prohibited
      }
    }
```

只阻断形态（`dns_active=False`）用于 OFF 的关闭阶段和修复式开启（修订 E 及以前还用于入口迁移）：没有 `dns_nat_output` 链，`dns_zone_output` 最前面多两条拒绝，两个集合、`core_mark` 和 `output` 与完整形态相同：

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

| 链或集合 | 挂载点 | 作用 |
| --- | --- | --- |
| `lan_v4`、`lan_v6` | 集合（`flags interval`） | 私网范围，与策略规则 `18390`–`18395`（IPv6 `18390`–`18392`）相同 |
| `dns_zone_output` | output，`raw`（早于连接跟踪） | 入口回包的身份、DNS 分类（见“DNS 接管”）；只阻断形态在最前面拒绝新的应用 DNS 和对入口的直接访问 |
| `core_mark` | output，`mangle`（连接跟踪之后） | 核心 UID 的 socket 发起的连接（`ct direction original`）在 conntrack 记录上设核心连接标记 `0x04000000`，不与 DNS 标记 `0x02000000` 重叠 |
| `dns_nat_output` | nat output，`-100`；只在完整形态 | 设 DNS 标记并 DNAT 到 `127.0.0.1:40` |
| `output` | filter output，`-10`，`policy drop` | 本机发出的包，按下表 20 条规则依次判断 |

2026-11-28 修订去掉了 `forward` 链（2026-11-27 修订用它让转发的 IPv4 只能进 TUN）：转发的流量按主表转发，不经 TUN，也不被过滤。没有 input 或 prerouting 链。Gemini 建议加 input 链丢弃容器发往本机地址的 DNS，没有采纳：它与 TUN 不接管 Docker 的决定冲突，还会让容器 DNS 一直失败。

`output` 链的规则：

| 条 | 规则（简写） | 作用 |
| --- | --- | --- |
| 1 | `oifname "lo" … th sport 40 ct zone 20262 ct mark & 0x2000000 != 0 ct direction reply accept` | 本功能识别的 DNS 回包放行（不变） |
| 2 | `th dport 53 oifname != "xq-tun" reject` | 不经 `xq-tun` 的 53 端口 TCP/UDP 拒绝，核心 UID 也一样（不变）；非核心的 IPv4 查询到这里时已被改写到入口 |
| 3 | `oifname "lo" accept` | `lo` 放行（不变） |
| 4 | `meta nfproto ipv4 oifname "xq-tun" accept` | 进 `xq-tun` 的 IPv4 放行（不变） |
| 5 | `meta nfproto ipv6 oifname "xq-tun" drop` | 新增：TUN 只有 IPv4。内核在 `attach` 关闭它的 IPv6 之前为它生成的 IPv6 包（TUN 启用时的 RS）在这里丢弃、单独计数 |
| 6、7 | `meta skuid 999 ip daddr 172.21.32.1 tcp dport 4066 accept`，`… meta l4proto udp accept` | 核心的 socket 到 Karing（不变） |
| 8 | `exthdr rt exists reject` | 新增：带 IPv6 路由头的包拒绝 |
| 9、10 | `ip option lsrr exists reject`，`ip option ssrr exists reject` | 新增：带 IPv4 宽松、严格源路由选项的包拒绝。第 8–10 条排在私网放行之前：私网放行只看第一跳，源路由的包可以经私网第一跳去往公网 |
| 11 | `meta skuid != 999 ip daddr @lan_v4 accept` | 新增：除核心外每个 UID 的 socket 直达私网 IPv4 |
| 12 | `meta skuid != 999 ip6 daddr @lan_v6 accept` | 新增：同上，IPv6 |
| 13 | `meta skuid != 999 reject` | 其他 UID 的 socket 一律拒绝（不变） |
| 14 | `meta skuid 999 reject` | 新增：核心的 socket 除第 6、7 条外什么都到不了，私网也不例外；此后只剩没有 socket 的包 |
| 15–17 | `oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 …` | 核心连接上没有 socket 的 tcp/4066 收尾包、UDP 和 related ICMP 发往 Karing（不变）。Windows 宿主在私网范围内时第 18 条同样放行这些包，这三条只在宿主不在私网范围内时才有区别 |
| 18 | `ip daddr @lan_v4 accept` | 新增：发往私网 IPv4 的没有 socket 的包：私网连接的收尾 ACK、RST、ICMP 错误，包括内核替转发的连接发出的 |
| 19 | `ip6 daddr @lan_v6 accept` | 新增：没有 socket 的 IPv6 控制包（RS、NS、MLD，发往 `ff02::/16`、`fe80::/10`），与 OFF 时一样放行 |
| 20 | `reject` | 其余拒绝（不变）；现在只剩没有 socket、不发往私网、不带核心连接标记的包 |

源路由：普通进程能给数据报加 IPv6 第 4 类路由头，第 8 条对它们有意义；设置 IPv4 LSRR/SSRR 没有 `CAP_NET_RAW` 时得到 `EPERM`，第 9、10 条只对有特权的进程有意义（在本机内核上核对过）。2026-12-09 复核（[TUN 方案对比](../../../TUN方案对比.md)第 19 条认为这个 `EPERM` 来自第 9、10 条）：本机内核 6.18.58 上，普通用户的 `setsockopt(IP_OPTIONS)` 设置 LSRR、SSRR 本身就返回 `EPERM`，在没有任何 nft 规则的新网络命名空间里也一样，还没到发送；记录路由（RR）和时间戳（TS）选项可以设置；在自己的用户命名空间里映射为 root 时四种都能设置。所以这里的 `EPERM` 来自内核的能力检查，不是第 9、10 条。第 19 条记下 Docker 机器的 5.4 内核上普通用户可以设置成功：在那样的内核上第 9、10 条对所有 UID 都有意义。`tests/netns-check.py` 的 `source_route` 组带对照组证明了这三条。

没有 socket 的包：内核替已关闭的 socket 发出的包（TIME_WAIT 的 ACK、孤儿 socket 最后的数据和 FIN、RST、ICMP 错误），以及内核控制 socket 发出的 NDISC、MLD 包（没有基于文件的 socket），都没有 socket 属主，任何 `meta skuid` 条件（`==` 和 `!=` 都一样）对它们都不成立。所以放行这类包的规则排在第 13、14 条之后（到这里时，有 socket 的包都已放行或拒绝）：第 15–17 条只认 conntrack 记录上的核心连接标记，别人发起的连接上核心只发应答方向的包，这样的连接永远不带这个标记；第 18、19 条放行发往私网的。DNS 分类同理：无 socket 的 53 端口包也进 zone，被改写的 TCP 查询由客户端先关闭时，它的最后一个 ACK 才能按映射还原。

这些规则的来由：2026-11-27 在原机器（2026-11-14 版本）查明，`output` 链末尾 reject 的计数（正常运行时约每分钟 12 个）不是泄漏，主要是核心主动关闭到 Karing（`172.21.32.1:4066`）的连接后，内核替 TIME_WAIT/孤儿 socket 补发的最后一个纯 ACK：它没有 socket 属主，经 `eth0` 发出，被最后一条 reject 丢弃，Karing 随之重传 FIN；主要触发者是 systemd-timesyncd 的 NTP 轮询（经 TUN 走 SOCKS5 UDP ASSOCIATE，约 10 秒后核心关闭控制连接）。少量是 `eth0`、`xq-tun` 链路本地地址的 IPv6 RS/MLD/NS；另有被改写的 TCP DNS 在客户端 TIME_WAIT 时的最后一个 ACK，它不进 DNS zone、不被还原，命中 `dport 53 oifname != "xq-tun" reject`（查询本身已得到应答）。2026-11-27 修订用 `core_mark` 链放行核心连接的收尾包，让无 socket 的 53 端口包也进 DNS zone，并关闭 `xq-tun` 的 IPv6；`eth0` 上的 IPv6 控制包仍由最后一条拒绝（2026-11-28 修订由第 19 条放行）。

2026-11-28 在原机器上对 2026-11-27 修订的计数（02:18:44 ON 之后到 02:33:42，详见部署记录）：

- 最后一条 reject 从 ON 起只计了 1 个包（见下面 `xq-tun` 一条），02:23:25–02:33:42 的 617 秒内没有增加；2026-11-14 版本约每分钟 12 个。`core_mark` 的 tcp/4066 放行规则放行了 27 个 52 字节的纯 ACK，都是核心连接上没有 socket 的收尾包，与核心经 SOCKS5 中继的 27 个 NTP 数据报数量相同（同一来源是推断）；UDP 和 related ICMP 两条没有命中，其他 UID 借不到这个标记只由网络命名空间测试证明。
- 10 次由客户端先关闭的 TCP DNS 查询全部得到应答，连接在 zone `20262` 中走到 TIME_WAIT；`dport 53 oifname != "xq-tun" reject` 一直为 0，`TcpRetransSegs` 不变、`TCPAbortOnTimeout` 为 0（2026-11-14 版本：两个这样的连接就让这条规则计 20 个；同一批 4 个发往 53 端口的 TCP 查询让 `TCPAbortOnTimeout` 加 4，每条连接一次）。核心要晚约 48 秒到 1 分钟以上才关闭被接管的连接，见“已知限制”。
- 入口回包身份规则（`dns_zone_output` 中的 `th sport 40 meta skuid != 999 counter drop`）计数为 0，同期 `output` 链放行了 138 个核心从入口发出的回包，没有误伤；它的拦截效果没有机会出现，只由网络命名空间测试证明。
- 关闭 `xq-tun` 的 IPv6 挡不住它上面的第一个 IPv6 包：核心启动、启用 TUN 时，内核随即为它生成一个 IPv6 包，`attach` 关闭 IPv6 之前它已被最后一条 reject 拒绝（没有发出，不是泄漏）。两次核心启动（02:18:43、03:20:14）之后计数相同：最后一条 reject 1 个包、48 字节；`/proc/net/dev_snmp6/xq-tun` 的 `Ip6OutRequests` 1、`Ip6OutTransmits` 0、`Ip6OutDiscards` 0、`Icmp6OutMsgs` 0。48 字节是不带链路层地址选项的路由器请求（RS）的大小，这是按计数推断，没有抓包。所以核心启动时这条 reject 约多计 1 个包（核对过的两次核心启动都是如此）。控制器 `attach_routes()` 中 “IPv6 never starts on it” 的注释和 `disable_tun_ipv6()` 文档字符串中 “no router or multicast solicitation for the guard to reject” 的说法因此都不准确，下一次修订一并更正（2026-11-28 修订已更正，并由第 5 条丢弃这个包、单独计数）。
- `eth0` 保留 IPv6（只有链路本地地址），它自己的 RS 和 MLD 仍会偶尔计入最后一条 reject；这次没有观察到。
- 当天下午虚拟机冷启动之后观察到了：16:28:21 的 ON 之后，到 16:32 最后一条 reject 共计 3 个包、160 字节。1 个是核心建 TUN 时 `xq-tun` 的 RS（48 字节）；2 个是 `eth0` 发出的 56 字节包：`eth0` 自己的计数为请求 RS 16 个、发出 14 个，差的 2 个就是它们，56 字节是带源链路层地址选项的 RS 的大小（按计数推断，没有抓包）。冷启动后 `eth0` 按指数退避一直发 RS（从 4 秒起倍增，最长 3600 秒），ON 之后发出的被拒：之后约 2 小时内还有 4–5 个，此后每小时 1 个。上午那次 617 秒的计数没有看到，是因为虚拟机当时已运行很久，间隔已是每小时一次。这些包是内核控制 socket 发出的，任何 `meta skuid` 条件对它们都不成立，于是落到最后一条。不是泄漏：它们是链路本地组播，在本机被拒。2026-11-28 修订由第 19 条放行发往 `lan_v6` 的这类包（与 OFF 时一样），由第 5 条单独丢弃进 `xq-tun` 的 IPv6，最后一条 reject 只剩真正的异常。

2026-11-29 在原机器上对 2026-11-28 修订的计数（详见部署记录的“2026-11-29 部署与验收”）：

- 00:33:16 ON 之后约 1.5 分钟：第 5 条 1 个包、48 字节，即核心建 TUN 时 `xq-tun` 的 RS（2026-11-27 修订中它落到最后一条 reject）；第 18 条 15 个包、每个 40 字节，是不带选项的 TCP RST 的大小，可能是内核对 Karing 迟到的包的应答，那些包属于 OFF 停掉的旧核心的连接（推断，没有抓包；此前这类包落到最后一条 reject）；第 2、13、14 条和最后一条 reject 为 0。随后普通账号 `ping -c 1 -W 2 172.21.32.1` 一次，第 11 条从 0 计到 1 个包、84 字节，第 13 条和最后一条 reject 仍为 0。
- 虚拟机冷启动后 00:45:51 ON，到 00:47:49：第 5 条同样是 1 个包、48 字节；第 19 条 1 个包、56 字节，即冷启动之后 `eth0` 的 RS，现在被放行，不再像 2026-11-28 下午那样落到最后一条 reject；第 18 条 2 个包、80 字节；第 11–14 条和最后一条 reject 为 0。

规则的记录与识别：每次装入后，状态文件记下 `guard_digest`（`nft --stateless list table inet xq_proxy` 输出的 sha256）、`guard_source`（本版本按记录生成的规则文本与该摘要拼接后的 sha256）和 `dns_active`。控制器据此把内核中的规则分为五种：

| 状态 | 含义 | `status` | `attach` | ON |
| --- | --- | --- | --- | --- |
| `missing` | 没有 `inet xq_proxy` 表 | `防直连规则表缺失` | 拒绝 | 修复式开启 |
| `altered` | 与记录的摘要不符（链被清空、规则被改、同名的别的表） | `DNS 接管或防直连规则与已安装摘要不匹配` | 拒绝 | 修复式开启 |
| `blocking` | 记录的是只阻断形态：一次 ON 还没有完成 | `开启尚未完成（…）：防直连规则停在只阻断形态：…` | 拒绝 | 继续完成开启 |
| `stale` | 摘要相符，但不是本版本按记录生成的（升级后尚未重载，或旧状态文件没有 `guard_source`） | `已加载的防直连规则不是本版本控制器生成的规则（升级后尚未重新加载）；防直连仍然有效，请执行 xq_proxyon 重新加载` | 放行 | 就地重载 |
| `full` | 本版本的完整形态 | 正常 | 放行 | — |

`stale` 从不阻塞 OFF 和 `boot-off`。只是规则来源不同时，再次 ON 就地重载、不重启健康的核心。在 ON 状态下直接替换控制器不受支持：修订 F 起，从 2026-11-27 及更早的版本这样替换后，旧形态的 `18402` 算别人的规则、ON 被拒绝，指向 1053 的映射也不再迁移；先 OFF，再按“升级已有安装”用 `upgrade.py`。

## 路由

每个族、每个优先级恰好一条规则（`ip rule add pref <优先级> …` 的写法）：

| 族 | 优先级 | 规则 | 作用 |
| --- | --- | --- | --- |
| IPv4 | `18388` | `iif lo ipproto udp dport 53 lookup 20260` | 本机发出的 UDP 53 查表 `20260`（TUN 或黑洞），排在私网规则之前，见“DNS 接管” |
| IPv4 | `18389` | `iif lo ipproto tcp dport 53 lookup 20260` | 同上，TCP |
| IPv4 | `18390`–`18395` | `iif lo to <范围> lookup main`，依次为 `10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.0.0/16`、`224.0.0.0/4`、`255.255.255.255/32` | 本机发往私网、链路本地、组播和广播地址的流量查主表，从物理网卡直连 |
| IPv4 | `18400` | `iif xq-tun lookup main` | 不变：从 TUN 进来的包查主表；`18402` 带 `iif lo` 之后没有这条也会查到主表，为兼容保留，无害 |
| IPv4 | `18401` | `uidrange <核心 UID>-<核心 UID> lookup main` | 不变：核心经主表从物理网卡到 Karing |
| IPv4 | `18402` | `iif lo lookup 20260` | 本机发出的其余流量查表 `20260`；2026-11-27 及更早的修订为 `lookup 20260`，不限入接口，修订 F 起算别人的规则 |
| IPv6 | `18388`、`18389` | `iif lo ipproto udp dport 53 unreachable`、`iif lo ipproto tcp dport 53 unreachable` | 本机发出的 IPv6 DNS 不可达（`ENETUNREACH`），绑定了设备的也一样 |
| IPv6 | `18390`–`18392` | `iif lo to <范围> lookup main`，依次为 `fc00::/7`、`fe80::/10`、`ff00::/8` | 与 IPv4 的私网规则相同（同 VPS 方案）；IPv6 组播和链路本地地址本来就由 local 表和绑定设备的查询处理，`fc00::/7` 靠这条规则 |
| IPv6 | `18402` | `iif lo lookup 20260` | 同 IPv4；表 `20260` 的 IPv6 只有不可达默认路由。2026-11-27 及更早的修订为 `lookup 20260`，修订 F 起算别人的规则 |

local 表的规则排在这些规则之前，loopback、本机地址和 `10.255.255.254` 仍走 local 路由。顺序决定结果：DNS 规则在私网规则之前，发往私网 resolver 的 DNS 也进表 `20260`；私网规则在 `18401` 之前，核心发往私网的流量同样查主表（防直连规则只让它的 socket 到 Karing），它的 53 端口流量进自己的 TUN。

`iif lo` 匹配两类查询：本机发出的流量的路由查询，以及本机接收的包的反向路径检查（内核以 `lo`、uid 0 做这次查询）。所以私网规则也让来自私网地址的包按主表通过反向路径检查，Windows 发起的连接在严格 `rp_filter` 下同样通过。转发的包按自己的入接口查询，不匹配其中任何一条（`18400` 只匹配从 TUN 进来的包），按主表转发：不进 TUN，防直连规则也没有 `forward` 链过滤它们。内核替转发的连接发出的 ICMP 错误和 RST 是本机发出、没有 socket 的包，按 `lo` 查询，只有对端在私网范围内时才直达，所以网桥和命名空间的子网要在私网范围内（Docker 的默认地址池都在）。

保留优先级：IPv4 `18388`–`18395`、`18400`–`18402`，IPv6 `18388`–`18392`、`18402`（IPv6 不再保留 `18400`、`18401`：没有哪个修订在那里加过 IPv6 规则）。从 OFF 开启时，这些优先级上有别人的规则即拒绝，例如 `Reserved policy routing priority is already in use (-4: 18390; reserved: 18388–18395, 18400–18402)`；只有本功能自己的规则时，说明上一次 OFF 没有完成（见“ON 与 OFF 的顺序”）。

旧的 `18402`：2026-11-27 及更早的修订加的 `lookup 20260`（不限入接口）。修订 E 及以前把它算作本功能的规则：ON 替换它，`attach` 遇到它就拒绝，OFF 和 `boot-off` 最后删除它。修订 F 起它是别人的规则：

- 干净 ON 拒绝，不改动任何东西：`Reserved policy routing priority is already in use (-4: 18402; reserved: 18388–18395, 18400–18402)`（IPv6 为 `-6: 18402; reserved: 18388–18392, 18402`）。
- 已是 ON 时的 ON 和 `attach` 拒绝，防直连规则保留：`策略路由优先级 18402（-4）已有不属于本功能或被改动的规则；guard 保留，拒绝覆盖`。
- OFF 和 `boot-off` 保留它，照常完成；OFF 状态的 `status` 不把它算作残留。ON 状态下 `status` 报 `IPv4 TUN 路由规则缺失或不匹配`（IPv6 为 `IPv6 阻断路由规则缺失或不匹配`），无论本功能的 `18402` 是否也在。

按 `upgrade.py` 的流程从干净的 OFF 升级时内核中没有它（`upgrade.py` 拒绝 `18400`–`18402` 上的任何规则），只有在 ON 状态下手工把旧控制器换成新版本才会留下。手工删除时先 `xq_proxyoff`（OFF 删掉本功能自己的 `18402`，保留旧规则），再用 `ip -4 rule show pref 18402`、`ip -6 rule show pref 18402` 确认剩下的是旧规则（显示为 `18402: from all lookup 20260`，没有 `iif lo`），然后执行 `sudo ip -4 rule del pref 18402 lookup 20260`、`sudo ip -6 rule del pref 18402 lookup 20260`。这两条命令不区分有没有 `iif lo`：ON 时执行，删掉的可能是本功能现在的规则（带 `iif lo`），本机发往公网的流量随即被防直连规则拒绝（不会直连），要再执行 `xq_proxyon` 补回。

表 `20260`：

| 路由 | 存在时间 | 作用 |
| --- | --- | --- |
| `default dev xq-tun`（metric 0） | `attach` 在核心建好 TUN 后添加，TUN 消失时随之消失 | 本机发出的非核心 IPv4（私网地址除外）和 53 端口的 IPv4 进入 TUN |
| `blackhole default metric 32760` | ON 在启动核心之前加上，OFF、`boot-off` 删除 | TUN 路由不在时，没有绑定设备的这些 IPv4 止于黑洞（`EINVAL`），不落到主表 |
| IPv6 `unreachable default metric 1024` | 同上 | 没有绑定设备的 IPv6（私网范围除外）不可达；绑定了设备的查询越过它落到主表（WSL NAT 下主表没有 IPv6 默认路由），剩下的由防直连规则拒绝 |

黑洞的限制：它只拦没有绑定设备的流量。绑定了设备的 socket（`SO_BINDTODEVICE`、`IP_UNICAST_IF`、`IP_PKTINFO` 指定网卡）查表失败后，内核把带出口网卡的查找当作 on-link，直接从该网卡发出；这类流量只由防直连规则的 socket 属主拒绝（`meta skuid != <核心 UID> reject`）挡住。整张 `inet xq_proxy` 表被清空时，它们越过黑洞：按 on-link 从绑定的网卡发出（不经网关），可以直达 Windows 宿主等同一网段的主机，53 端口的查询也一样（见“nftables 规则集被整体清空”）。发往私网地址的其他流量本来就按主表直连，与此无关。

`attach`（`xq-proxy.service` 的 `ExecStartPost`，以 root 运行）：

- 先核对 `prepare` 为这次启动写下的记录，不符时拒绝（见“ON 与 OFF 的顺序”的“核心启动记录”）。
- 只在记录中的完整形态规则已加载时附加路由（`full` 或 `stale`）；`missing`、`altered`、`blocking` 都拒绝。
- 最多等约 5 秒，直到 `xq-tun` 恰好只有 `172.30.255.1/30` 且已启用（UP）；第一次查到设备就写 `net.ipv6.conf.xq-tun.disable_ipv6=1`，只关这一个网卡的 IPv6。这一步排在入口和规则的检查之后；原机器核对过的两次核心启动后，最后一条 reject 都有 1 个按大小和计数推断为 `xq-tun` 路由器请求的包，可见这一步晚于核心启用 TUN（推断，没有抓包），见“防直连规则”。2026-11-28 修订由防直连规则第 5 条丢弃这个包，不再计入最后一条 reject。超时时说明缺的是哪一项。
- 碰路由之前再核对一次 ON 标记，OFF 已开始时报 `关闭操作已开始，拒绝附加路由`。
- 补齐缺少的规则和常驻路由，只在没有可用的 TUN 路由时添加它；不再清空表 `20260`，也不替换任何规则。然后等待核心在 `127.0.0.1:40` 上的 TCP/UDP 监听（约 3 秒内），期间出现外来监听即拒绝；最后把记录标为已确认。它不写 `state.json`。

添加规则时，保留优先级上只要不是恰好一条本功能的规则就拒绝：`策略路由优先级 <N>（-4）已有不属于本功能或被改动的规则；guard 保留，拒绝覆盖`；核心 UID 变化时只替换本功能自己的旧 `18401`。2026-11-28 修订先判定所有优先级、再做第一处改动，任何拒绝都不改动规则；改动之后重新列出，每个优先级必须恰好是要的那条规则，否则报 `策略路由优先级 <N>（<族>）改动后不是本功能的规则；guard 保留`。OFF 只删本功能自己的规则（按完整选择器）和表 `20260` 中本功能的路由，删完重新列出核对；别人在同一优先级或同一张表里的规则和路由保留。内核按选择器删掉第一条匹配的规则，所以排在本功能规则之前、选择器也能匹配的别人的规则存在时，不误删别人的：本功能的规则保留，OFF 报错并说明要先移走那条规则。删除失败时报 `本功能的 -4 策略路由删除失败；guard 保留：…` 或 `路由表 20260 中本功能的 -4 路由删除失败；guard 保留：…`。

内核以 `ipv6.disable=1` 启动时，OFF、`boot-off` 和 OFF 状态的检查跳过 IPv6；ON 在这种内核上仍在第一次改动前失败。Windows 宿主不在私网范围内、而物理网卡的反向路径过滤为严格模式（`all` 与该网卡取较大值为 `rp_filter=1`）时，内核会丢弃 Karing 的回包，`status` 报告这一项；宿主在私网范围内时（WSL NAT 下即如此），回包的反向路径检查按私网规则查主表，严格模式也通过，2026-11-28 修订不再报告。控制器不写任何 `rp_filter`。

## ON 与 OFF 的顺序

ON 先判断起点。没有 ON 标记，并且没有本功能的任何残留——核心未运行、没有 `inet xq_proxy` 表、保留优先级（见“路由”）上没有本功能的规则、表 `20260` 中没有本功能的路由、zone `20262` 中没有本功能的 DNS 映射——才算干净的 OFF。这与 OFF 状态下 `status` 报告残留用的是同一个判定，只是遗留的运行期标记 `/run/xq-proxy-enabled` 不妨碍走干净路径。其余情况（已是 ON，或 OFF 但有残留）都按“先保护”的顺序处理。

从干净的 OFF 开启（先证明，后改动）：

1. 只读检查依赖和 DNS 接管资源：`/usr/sbin/conntrack` 可执行；其他 nft 表没有使用 conntrack mark/zone；zone `20262` 中没有别人的连接；端口 `40` 上没有任何监听（此时没有核心，任何 socket 都算外来）。
2. 入口和单元前提：`ip_unprivileged_port_start` 大于 40；systemd 已加载的 `xq-proxy.service` 带 `CAP_NET_BIND_SERVICE`，以特权（`+`）执行 `prepare` 和 `attach`，`NeedDaemonReload=no`。
3. resolver 预检：按 glibc 的读法有可接管的 IPv4 DNS（修订 E 及以前还要求不是旧版 TUN resolver）。
4. 只读检查路由资源和账号：有物理默认网关；保留优先级和表 `20260` 上没有别人的对象；TUN 子网 `172.30.255.0/30` 未被占用；原 resolver 能安全备份；专用账号 `xq-proxy` 存在；没有名为 `xq-tun` 的网络接口（此时没有核心，同名接口是别人的，核心建不了自己的 TUN；2026-12-04 修订 A 起）。
5. 以 `xq-proxy` 用户经 Karing 走一遍核心 DNS 的路径（`DOH_PROBE`，2026-12-04 修订 A 起；之前只做 SOCKS5 握手），全程不超过 8 秒：无认证 SOCKS5 握手；`CONNECT 1.1.1.1:443`，按地址类型读完应答；以 `cloudflare-dns.com` 校验证书完成 TLS；发一次 DoH 查询（2026-12-09 修订 D 起为 `POST /dns-query`，与核心相同；之前为 `GET`），应答须是这次查询的 DNS 应答。四步失败分别报 `Karing <网关>:4066 SOCKS5 握手失败：…`、`Karing <网关>:4066 没有接受到 cloudflare-dns.com（1.1.1.1:443）的代理连接：…`、`经 Karing 与 cloudflare-dns.com（1.1.1.1:443）的 TLS 失败（节点不可用、订阅失效或被拦截）：…`、`经 Karing 向 cloudflare-dns.com（1.1.1.1:443）的 DoH 查询没有得到应答：…`。此时还没有防直连规则，这些连接只到 Windows 网关。
6. 生成核心配置，写成 `/etc/xq-proxy/` 中的临时候选文件（该目录不存在时用系统临时目录）交给 `sing-box check`，随后删除候选文件；已安装的 `sing-box.json` 此时不动。
7. 删除 zone `20262` 中本功能以前留下的连接（见“conntrack 清理与 zone 归属”）。此时没有规则往 zone 里加条目，被删的都不是映射，不影响网络。
8. 以上全部通过，才保存新的状态（第一次存盘就记下 `dns_zone`、`dns_mark` 和 `dns_port=40`，阶段 `starting`，崩溃后 OFF 也能清理）、写入 ON 标记、安装完整的防直连和 DNS 接管规则、写入运行期标记和刚通过校验的配置、加上策略规则和常驻路由（都在核心启动之前），然后删除上一次启动的记录、`systemctl reset-failed` 并重启 `xq-proxy.service`（这次调用最多等 45 秒）。systemd 先以 root 运行 `prepare` 记下这次启动；核心启动后，`attach` 核对记录、附加 TUN 路由、等待入口监听，再把记录标为已确认。`systemctl restart` 返回之后，ON 要看到记录已确认、且属于 systemd 现在显示的这次启动，才记下阶段 `active`（见下面的“核心启动记录”）。2026-11-27 修订由 `attach` 记下阶段 `active` 和运行中的配置与核心二进制摘要。
9. 输出状态并探测默认 DNS；配置不完整或探测失败时返回 1，防直连规则保留。

第 1–7 步任何一步失败，网络与执行前相同：没有写入 ON 标记和 `/run` 标记，没有防直连表，状态文件、路由、核心和已安装的配置都未改动。报错以 `；未改变网络` 结尾并写明原因，不提示执行 OFF，退出码为 1。例如 Windows 网关的 4066 端口拒绝连接时（原因部分随情况而变，连接超时则是 `TimeoutError: timed out`）：

```text
xq-proxy: Karing 172.21.32.1:4066 SOCKS5 握手失败：ConnectionRefusedError: [Errno 111] Connection refused；未改变网络
```

第 7 步本身失败时同样以 `；未改变网络` 结尾，但此前可能已删掉一部分本功能留下的无害连接。握手之后 Karing 才不可用的情况不在这一保证之内：核心照常启动，由第 9 步的默认 DNS 探测报告失败，防直连规则保留。

已是 ON，或 OFF 但有残留（先保护，后检查）：

1. 已是 ON、而防直连规则缺失或与记录不符时（修复式开启），先装上并记录只阻断规则，阶段记为 `repairing`，journal 记 WARNING `guard missing while ON: block-only guard loaded before the checks`（不符时为 `guard altered …`），然后才做可能拒绝的检查。只阻断规则只需要已保存的核心 UID、Windows 网关和物理网卡。
2. 改动前检查：conntrack、其他 nft 表的 conntrack mark/zone、zone `20262` 中别人的连接、端口 `40` 上运行中核心以外的监听；已有 ON 标记时还检查已加载的单元（`CAP_NET_BIND_SERVICE`，以特权执行的 `prepare` 和 `attach`，`NeedDaemonReload=no`），没有 ON 标记时检查端口门槛和单元两项入口前提。任一不满足即拒绝。已有 ON 标记、且记录中是只阻断规则时（刚装上的，或上一次未完成的开启留下的），报错说明当前处境和两条出路，例如修复式开启时端口 40 被别的程序占用：

   ```text
   xq-proxy: 开启尚未完成（上一次 xq_proxyon 中断、失败或被拒绝）：DNS 端口 40 已被其他进程占用，拒绝启用：…。防直连规则停在只阻断形态：新 DNS 被拒绝，不是直连；其余流量除私网地址外只能经 TUN 走代理，否则被拒绝。处理好这一项之后请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭
   未自动回退直连。恢复原网络请执行 sudo xq-proxyctl off。
   ```

   否则这次执行不改动任何东西，原样报出原因：已有 ON 标记时附带 `未自动回退直连…` 的提示，没有 ON 标记时通常附带 `上一次关闭没有完成…` 的提示。
3. 已是 ON 时重新装回已保存的完整规则和运行期标记。没有 ON 标记时检查保留优先级、表 `20260` 和 TUN 子网：上面有别人的规则或路由，以 `Reserved policy routing priority is already in use (<族>: <优先级>; reserved: <范围>)` 或 `Reserved routing table is already in use` 拒绝；只有本功能自己的规则和路由，说明上一次 OFF 没有完成，拒绝并给出出路（条数随残留而变；2026-11-28 修订起规则全在时为 `-4 11 条、-6 6 条`），不改动任何东西：

   ```text
   xq-proxy: 上一次 xq_proxyoff 没有完成：本功能的策略路由（-4 11 条、-6 6 条）和路由表 20260 中的路由（-4 1 条、-6 1 条）还在；请先执行 xq_proxyoff，再执行 xq_proxyon
   上一次关闭没有完成，本功能的残留配置仍在：请执行 xq_proxyoff（sudo xq-proxyctl off）完成清理；要开启代理，请在它完成之后再执行 xq_proxyon。
   ```

4. 写入 ON 标记，按当前网关、网卡和核心 UID 安装完整规则（这些有变化时，新端点在新规则装好之后才写入状态），再以 `xq-proxy` 用户做 SOCKS5 握手。握手失败时报 `Karing <网关>:4066 SOCKS5 握手失败：…`，并提示 `未自动回退直连。恢复原网络请执行 sudo xq-proxyctl off。`；ON 标记和防直连规则保留，运行中的核心和路由不动。
5. 生成新配置，先写成候选文件交给 `sing-box check`，通过之后才替换 `/etc/xq-proxy/sing-box.json`（2026-12-04 修订 A 起；之前先写入再校验，被拒绝的配置会留在磁盘上）；补齐缺少的策略规则和常驻路由。
6. 启动核心前先 `systemctl reset-failed`，清掉此前失败留下的状态（2026-12-04 修订 A 起单元没有启动次数上限：`StartLimitIntervalSec=0`，`Restart=always` 按 `RestartSteps`、`RestartMaxDelaySec` 自行退避；更早的单元有上限）。没有 ON 标记时总是启动核心；已是 ON 时只在需要时重启：核心未运行；上游、网卡或代理用户变化；TUN 不存在、未启用或地址不符；入口 40 的 TCP/UDP 监听不完整；运行中的核心没有这次启动的已确认记录，或记录的配置、核心二进制摘要与磁盘上的不符（2026-11-27 修订按状态文件中的运行版本摘要判断）。重启时先把阶段记为 `starting`，再像干净路径那样删除旧记录、重启并核对记录。否则就地附加 TUN 路由、记下阶段 `active`，保持同一核心进程（2026-11-28 原机器上 2026-11-27 修订的重复 ON 即如此：MainPID 不变，journal 只有 `on completed`，没有 `attach completed`）。防直连规则、策略规则、路由和 resolver 的问题都在不重启核心的情况下修好：重启会断开全部经代理的连接，却修不好它们。
7. 输出状态并探测默认 DNS；配置不完整或探测失败时返回 1，防直连规则保留。

这条路径上的失败不会撤除已有的保护；需要普通网络时明确执行 OFF。ON 完成后 journal 记 `on completed: configuration and default DNS healthy; controller <控制器 sha256 的前 12 位>`（当前源文件修订 G 为 `704305c42dcc`，已部署修订 F 为 `2286fa54b7c1`，修订 E 为 `b326a0d8d087`，修订 D 为 `51cacb56db50`，修订 C 为 `072373a8e6c1`，修订 B 为 `a77a5d894e08`，修订 A 为 `6b45c3c2b2e1`，2026-11-28 修订为 `a744affb0ad6`，2026-11-27 修订为 `13d565953691`），检查失败时为 `on completed: health check failed; direct-traffic guard retained; controller …`（WARNING）。

OFF（包括启动时的 `boot-off`）：

1. 需要清理映射时，先确认 conntrack 可用，不可用即报错，不做任何改动。OFF 从不改写 resolv.conf（修订 E 及以前在 resolver 仍是旧版残留时恢复原 resolver，见“DNS 接管”）。
2. 把防直连规则换成只阻断形态（关闭阶段）：在连接跟踪之前拒绝新的应用 DNS，去掉 DNS NAT 链，不再产生新映射。
3. 删除 ON 标记（阶段 `disabling`），再停止核心；systemd 不会在 OFF 期间重新拉起它（`prepare` 没有 ON 标记时拒绝启动核心）。核心停止后删除核心启动记录，删不掉也不影响 OFF。
4. 用 `conntrack -D -f ipv4 --zone 20262 --mark 0x2000000/0x2000000` 删除本功能的全部 DNS 映射（无论指向 40 还是旧入口 1053），以重新列出的结果为准。已连接的 UDP socket 因此在 OFF 后改用 WSL 原 DNS，再次 ON 时重新被接管。
5. 只删除本功能自己的策略规则和表 `20260` 中的路由（含黑洞），删完重新列出核对；旧形态的 `18402`（不限入接口）修订 F 起算别人的规则，保留（修订 E 及以前最后删它）。
6. 删除 `inet xq_proxy` 表。此后查询直接发往 WSL 原 DNS。
7. 删除 zone `20262` 中本功能留下的其他连接，同样以重新列出为准。
8. 删除运行期标记，阶段记为 `off`，输出状态。

任何一步失败都停在那里，第 6 步之前已装上的只阻断规则保留；排除原因后再次执行 OFF 会继续清理。OFF 的退出码就是最后 `status` 的退出码，只有一个例外：本功能的东西已清理干净、只剩 zone `20262` 中别人的连接（或 zone 无法列出）时，OFF 返回 0，并在状态末尾打印：

```text
警告：关闭已完成；上面列出的 DNS conntrack zone 问题不影响现在的网络，但下一次 xq_proxyon 会因此拒绝启用
```

journal 完成事件为 `off completed: owned DNS mappings, routes and guard removed (<规则/路由/表/核心摘要>); controller <控制器 sha256 的前 12 位>`（前缀见上文 ON 一段；2026-11-28 修订不带括号摘要）；有残留时为 `off completed: residual configuration detected (…); controller …`，只是无法核实时（修订 D 起）为 `off completed: could not verify that nothing is left (…); controller …`，只剩 zone 问题时为 `off completed: owned DNS mappings, routes and guard removed, but the DNS conntrack zone keeps the next ON from starting (…); controller …`，这两种记为 WARNING。`boot-off` 的事件以 `boot-off completed:` 开头，其余相同。ON 和 OFF 的完成事件末尾的 `controller` 后面是控制器文件 sha256 的前 12 位（当前源文件修订 G 为 `704305c42dcc`，已部署修订 F 为 `2286fa54b7c1`，修订 D 为 `51cacb56db50`，修订 C 为 `072373a8e6c1`，2026-12-05 修订 B 为 `a77a5d894e08`，2026-12-04 修订 A 为 `6b45c3c2b2e1`，2026-11-28 修订为 `a744affb0ad6`，2026-11-27 修订为 `13d565953691`），用来区分新旧版本写下的记录；2026-11-14、2026-11-15 版本的事件不带这一段。2026-11-28 原机器的 journal 中，升级前旧控制器 02:18:16 的 `off completed` 不带这一段，此后 2026-11-27 修订的 `on completed`、`off completed` 和 `boot-off completed` 都以 `controller 13d565953691` 结尾。

OFF 不再停止 `xq-proxy-boot.service`（2026-11-14、2026-11-15 版本的 OFF 会停止它）。2026-11-28 原机器上两种行为都看到了：升级前旧控制器的 OFF 在 02:18:15 停止了它；发行版重启时它由启动过程重新运行，2026-11-27 修订 03:20:03 的 OFF 之后它仍为 `active`。被停止的启动复位单元会在之后有人启动 `multi-user.target`（`systemctl isolate multi-user.target`、`systemctl default` 等）时被 systemd 再次启动，那时代理若已开启，它的 `boot-off` 会把代理关掉；有人重启这个单元也是一样。现在 `boot-off` 只在 systemd 仍处于启动过程（`SystemState` 为 `initializing` 或 `starting`）时复位（原机器 2026-11-28 03:18:47 发行版启动时照常复位，单元为 `active (exited)`）：

- 系统已在运行（`running`、`degraded` 等）时，journal 记 WARNING `boot-off refused: systemd SystemState is running, not starting up; nothing changed`，报 `xq-proxy-boot.service 只在系统启动过程中把代理复位为 OFF；现在 systemd 的 SystemState 是 running，不在启动过程中，没有改动任何配置。要关闭代理请执行 xq_proxyoff`，退出码 1，该单元记为失败，代理状态不变。这一分支只由离线测试覆盖，没有在宿主上运行过。
- 读不到 `SystemState`（`systemctl` 超时、缺失、失败或回答异常）时，journal 记 WARNING `boot-off: systemd SystemState cannot be read; resetting to OFF as at a start`，照常复位。`systemctl` 完全不能运行时，随后停止核心的一步仍会失败。

只删除 NAT 规则不足以清除已有映射；OFF 不清空全机 conntrack，只删除本功能在 zone `20262` 中的连接。

### 核心启动记录（2026-11-28 修订）

`xq-proxy.service` 的每次启动都有一份记录 `/run/xq-proxyctl/core.json`，放在控制锁的目录里（root 所有、0700），文件 root 所有、0600，随发行版每次启动消失：

```json
{
  "invocation": "<systemd 这次启动的 InvocationID，32 位小写十六进制>",
  "config_digest": "<sing-box.json 的 sha256>",
  "core_digest": "<sing-box 二进制的 sha256>",
  "loaded": false
}
```

- `prepare`（`ExecStartPre=+`，以 root 运行，在核心读取配置之前）：没有 ON 标记时报 `代理开关为 OFF（没有 ON 标记）；拒绝启动核心`；没有 systemd 的 `$INVOCATION_ID` 时报 `没有 systemd 的 $INVOCATION_ID：prepare 只由 xq-proxy.service 的 ExecStartPre 执行；拒绝启动核心`；配置或二进制读不了时报 `代理核心配置或二进制不可检查（…）；拒绝启动核心`。拒绝时核心不启动。否则写下这次启动的 `$INVOCATION_ID`、配置和核心二进制的摘要，`loaded` 为 `false`。它只读写文件，不运行命令。
- `attach`（`ExecStartPost=+`）只认这次启动的记录：`invocation` 等于自己的 `$INVOCATION_ID`、`loaded` 为 `false`、两个摘要与磁盘上的相同，否则报 `核心启动期间配置或二进制被修改，或核心不是由本版本服务单元启动；guard 保留，拒绝附加路由`。记录与控制锁一样，不跟随符号链接打开，只接受 root 专用的普通文件，否则报 `核心启动记录 /run/xq-proxyctl/core.json 不是 root 专用的普通文件（应为 root 所有、权限 0600）` 或 `…无法读取（…）`。路由附加好、入口在监听之后，`attach` 把 `loaded` 改为 `true`（确认）。
- ON 在重启核心之前删除上一次的记录；`systemctl restart` 返回之后，要看到记录已确认、且 `invocation` 等于 systemd 现在显示的 `InvocationID`，才记下阶段 `active`。否则报 `systemctl restart xq-proxy.service 已返回，但<原因>；guard 保留`，阶段停在 `starting`，原因为 `没有本次核心启动的加载记录（核心不是由当前版本的服务单元启动的）`、`核心的这次启动没有完成确认`，或记录、`InvocationID` 读不了的说明（`无法读取 xq-proxy.service 的 InvocationID：…`）。先删记录，是因为条件 `ConditionPathExists=/var/lib/xq-proxy/enabled` 不满足时 `systemctl restart` 什么也没启动也返回 0，而 systemd 在单元停止后仍显示上一次的 `InvocationID`、条件不满足时也不换新的：留着上一次的记录，这样的重启就会被当成成功。这次 `systemctl restart` 最多等 45 秒（停止 10 秒、`prepare` 和 `attach` 各 15 秒，再留余量），比等控制锁的 60 秒短。
- `status` 和修复式开启按同一份记录判断运行中的核心加载的是不是磁盘上的配置和二进制：没有这次启动的已确认记录时报上面两种原因之一，摘要不同时报 `当前核心尚未加载最新配置` 或 `代理核心二进制已变化，需要重启加载`。2026-11-27 修订的 `attach` 把运行版本摘要（`running_config_digest`、`running_core_digest`）写进 `state.json`；2026-11-28 修订至修订 E 每次保存状态时去掉这两项，不再读它们；修订 F 起也不再去掉（没有任何代码读或写它们）。
- OFF 在核心停止之后删除记录，删不掉也无妨：每次检查都把记录与 systemd 现在这次启动绑定，下一次启动会替换它。

行为变化：2026-11-27 修订的 `attach` 自己记下阶段 `active`，所以一次失败的 ON 之后，systemd 按 `Restart=on-failure` 自动重启的核心一旦附加了路由，那次 ON 就算完成了。2026-11-28 修订只有 ON 自己能完成 ON：自动重启的核心照样附加路由、确认记录，阶段却仍是 `starting`，`status` 报 `上一次 xq_proxyon 没有完成；核心随后已启动并附加路由（systemd 自动重启，或该次开启在确认后被中断）。请执行 xq_proxyon 完成开启`，返回 1。这时执行 `xq_proxyon`，核心若已运行这份配置，就不重启、就地完成。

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

`on`、`off`、`status`、`check`（修订 E）、`boot-off` 一次只运行一个，共用控制锁 `/run/xq-proxyctl/lock`；`prepare` 和 `attach` 由 systemd 在 `on` 持锁等待服务就绪时调用，不取锁（systemd 自动重启核心时没有 `on` 持锁，所以 `attach` 不替换任何规则）。锁目录里还有核心启动记录 `core.json`（见“ON 与 OFF 的顺序”）。

- 锁目录 `/run/xq-proxyctl` 缺失时以 0700 创建；必须是 root 所有、组和其他用户没有任何权限、不是符号链接的目录（`lstat` 核对）。锁文件以 `O_NOFOLLOW` 打开（缺失时以 0600 创建），必须是 root 专用的普通文件（`fstat` 核对）。不符合时拒绝执行，例如 `控制锁目录 /run/xq-proxyctl 不是 root 专用的目录（应为 root 所有、权限 0700，且不是符号链接）；拒绝执行。核实后删除它再重试（/run 每次启动都会重建）`。
- 另一个控制器持锁时最多等 60 秒（`check` 不等，立即以 4 跳过），之后报 `另一个 xq-proxyctl 正在执行：等待 60 秒后仍未拿到控制锁 /run/xq-proxyctl/lock；请等它结束后重试`，退出码 1，不附带恢复提示：这次执行什么都没改，状态归持锁者。`xq-proxy-boot.service` 的启动超时为 90 秒。
- 2026-11-14、2026-11-15 版本用 `/run/lock/xq-proxy.lock`，并且无限等待。新旧控制器的锁路径不同，手动混用时互不排斥；`upgrade.py` 不取锁，升级期间不要开关代理。

命令调用：

- 控制器、`install.py`、`upgrade.py` 的首行都是 `#!/usr/bin/python3 -I`，手动运行后两者也用 `sudo python3 -I …`。隔离模式不把脚本目录和当前目录放进模块搜索路径，也不读 `PYTHON*` 环境变量。
- Karing 握手探针（修订 E 起还有 `status` 的上游探测）以 `runuser -u xq-proxy -- /usr/bin/python3 -I -c …` 运行。2026-11-14、2026-11-15 版本没有 `-I`：`runuser` 保留当前目录，那里的 `socket.py`（或 `PYTHONPATH` 指向的模块）会以 `xq-proxy` 身份执行，而这个 UID 可以直接到达 Karing 和 Windows 宿主。
- 每个子进程固定 `cwd=/`、`PATH=/usr/sbin:/usr/bin:/sbin:/bin`、`LANG=C.UTF-8`，不继承调用者的环境（`sudo -E`、不带 `-` 的 `su`）和文件描述符（`close_fds`）。工具一律按绝对路径调用：`/usr/sbin/ip`、`/usr/sbin/nft`、`/usr/bin/ss`、`/usr/bin/systemctl`、`/usr/sbin/runuser`、`/usr/bin/python3`、`/usr/sbin/conntrack`、`/usr/bin/sing-box`。列出规则和路由时 `ip` 带 `-N`（表按编号显示），写入时也按编号指定表，与 `rt_tables` 中的名称无关。

## 依赖

安装命令见指南第 4 节：

- Python 3（`/usr/bin/python3`）、bash、systemd（`systemctl`、`systemd-analyze`）、WSL 提供的 `wslinfo`、curl。修订 D 的 `xq-proxy.service` 用 `StandardInput=file:`，要 systemd 236 以上。2026-11-28 修订读 `systemctl show` 的 `ExecStartPreEx`、`ExecStartPostEx` 属性来确认 `prepare`、`attach` 以特权执行，只在 Ubuntu 24.04 的 systemd 255 上核对过；没有这两个属性的 systemd 上，任何 ON 都会被拒绝（见“已知限制”）。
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
| `/var/lib/xq-proxy/state.json` | 仅 root 可读（目录 0700、文件 0600）：原 resolver 基线、上游端点与核心 UID、规则摘要与来源（`guard_digest`、`guard_source`、`dns_active`）、阶段（`starting`、`repairing`、`active`、`disabling`、`off`）、DNS zone/标记归属和映射指向的入口（`dns_port`）；2026-11-27 修订还记运行版本摘要，2026-11-28 修订至修订 E 保存时去掉 |
| `/var/lib/xq-proxy/enabled`、`/run/xq-proxy-enabled` | ON 标记与当前启动周期标记（后者 0644，供 `proxy.bash` 读取） |
| `/run/xq-proxyctl/lock` | 控制锁，目录 0700、文件 0600，均属 root |
| `/run/xq-proxyctl/core.json` | 核心启动记录（2026-11-28 修订），0600 root，由 `prepare` 写、`attach` 确认，ON 重启核心之前和 OFF 停止核心之后删除 |
| 内核资源 | nft 表 `inet xq_proxy`（集合 `lan_v4`、`lan_v6`，链 `dns_zone_output`、`core_mark`、`dns_nat_output`、`output`；2026-11-27 修订还有 `forward`）、策略规则 IPv4 `18388`–`18395`、`18400`–`18402`，IPv6 `18388`–`18392`、`18402`、路由表 `20260`（TUN 默认路由、`blackhole default metric 32760`、IPv6 `unreachable default metric 1024`）、`xq-tun` `172.30.255.1/30`（IPv6 关闭）、conntrack zone `20262` / DNS 标记 `0x02000000` / 核心连接标记 `0x04000000`、`127.0.0.1:40` |
| sysctl | 只写 `net.ipv6.conf.xq-tun.disable_ipv6`；只读 `net.ipv4.ip_unprivileged_port_start`、物理网卡的 `rp_filter` 和 `net.ipv4.ip_forward` |
| journal | 控制器标签 `xq-proxyctl`，`upgrade.py` 标签 `xq-proxy-upgrade` |

不要从其他机器复制 `state.json` 或生成的配置；首次 ON 会按目标机器重新生成。

## 检查

状态检查区分配置完整性与有时间限制的系统默认 DNS 探测；resolver 是 WSL 链接或被 WSL 重建，不再单独构成异常。`status` 取控制锁，所以看不到正在执行中的 ON。

ON 时按以下顺序检查，每个问题输出一行 `检查异常：…`：

1. 开启是否完成：停在只阻断形态、修复没有完成，或阶段不是 `active`（核心没有启动完成或还没有附加路由），都以 `开启尚未完成（上一次 xq_proxyon 中断、失败或被拒绝）：` 开头。2026-11-28 修订中，阶段不是 `active`、而运行中的核心有 `attach` 确认过的这次启动记录时（systemd 自动重启，或那次 ON 在确认之后被中断），改报 `上一次 xq_proxyon 没有完成；核心随后已启动并附加路由（systemd 自动重启，或该次开启在确认后被中断）。请执行 xq_proxyon 完成开启`。
2. DNS 入口和单元前提：端口门槛；已加载单元的 `CAP_NET_BIND_SERVICE`，以及（2026-11-28 修订起）以特权执行的 `prepare`、`attach` 和 `NeedDaemonReload=no`，缺哪项报哪项，例如 `xq-proxy.service 的单元文件已改动、尚未重新载入（NeedDaemonReload=yes）。请安装本版本的服务单元并执行 systemctl daemon-reload`。排在“核心未运行”之前，因为 `xq_proxyon` 修不好这些。
3. 核心运行。
4. 防直连规则：表缺失、与记录的摘要不符、不是本版本生成（stale）。
5. 运行期标记 `/run/xq-proxy-enabled`。
6. TUN 接口存在且启用，它的 IPv6 已关闭。
7. 策略规则（2026-11-28 修订起 17 条：IPv4 11 条、IPv6 6 条，每条单独报 `<名称>缺失或不匹配`，例如 `IPv4 私网直连路由规则（10.0.0.0/8）缺失或不匹配`；旧的 `18402` 报 `IPv4 TUN 路由规则缺失或不匹配`）、TUN 默认路由、IPv4 黑洞（缺失时报 `IPv4 黑洞回退路由缺失（TUN 消失后 IPv4 不再失败关闭）`）、IPv6 不可达路由。
8. 物理网卡不是严格的反向路径过滤；2026-11-28 修订只在 Windows 宿主不在私网范围内时检查（见“路由”）。
9. resolver：glibc 会查询的 nameserver 中有 IPv4。
10. DNS 入口：核心在 `127.0.0.1:40` 上完整监听 TCP 和 UDP，没有外来监听。
11. conntrack 可执行。
12. zone `20262` 中没有会让下一次 ON 拒绝的连接。
13. 核心配置与预期一致，运行中的核心已加载当前配置和二进制（2026-11-28 修订按核心启动记录判断，见“ON 与 OFF 的顺序”）。
14. Windows 网关和网卡与记录一致；不一致时报 `代理上游与当前 Windows 网关或网卡不一致`，需要再次 `xq_proxyon`。

全部通过后，再按 glibc 的顺序用 UDP 向会被查询的 IPv4 DNS 查询 `example.com` 的 A 记录，总计最多 4 秒。查询发出了却失败时，修订 E 起再以核心账号绕过核心、经 Karing 探测上游，上游正常时复测一次，见“2026-12-10 修订 E”。

OFF 时只检查本功能的残留（规则、路由和映射带计数）：`OFF 状态仍有代理核心或防火墙残留`（修订 E 及以前为 `…代理核心、防火墙或 TUN DNS 残留`）、运行期标记、`OFF 状态仍有 N 条 -4 策略路由残留`、`OFF 状态仍有路由表 20260 的 N 条 -4 路由残留`、`OFF 状态仍有 N 条本功能 DNS 映射`，以及无法列出这些对象的情况。有残留时显示 `OFF，但存在残留配置` 并建议 `xq_proxyoff`；没有残留、但 zone `20262` 中有别人的连接时显示 `OFF，但开启会被拒绝`；都没有时显示 `已关闭（恢复原网络）`。退出码见“使用”。

正常 ON 的关键输出如下，默认 DNS 地址取自目标机的 `/etc/resolv.conf`：

```text
代理状态：已开启（公网经代理；私网直连）
防直连：已开启
DNS 接管：应用 IPv4 TCP/UDP 53 → 127.0.0.1:40 → 代理 DoH；WSL 继续管理 resolver
配置检查：DNS 入口、接管规则、路由和运行版本正常
默认 DNS 连通性：成功（默认 DNS 10.255.255.254，example.com A）
```

配置异常时以 `默认 DNS 连通性：未探测（先修复配置异常）` 跳过探测；配置完整但探测失败时显示 `配置完整，但默认 DNS 探测失败；请检查上游和服务日志。`，修订 E 起其后是上游探测、复测和 `判断：` 行。两种情况都返回 1。`DNS 接管：` 一行按内核中实际加载的规则描述，不只看记录：

| 已加载的规则 | `DNS 接管：` 之后的文字 |
| --- | --- |
| 本版本的完整形态 | `应用 IPv4 TCP/UDP 53 → 127.0.0.1:40 → 代理 DoH；WSL 继续管理 resolver` |
| 其他版本生成的规则（stale） | 同上（修订 E 及以前，端口为记录中的入口，例如 `1053`） |
| 只阻断形态 | `暂停（防直连规则停在只阻断形态，新 DNS 被拒绝，不是直连）` |
| 表缺失 | `无（防直连规则表缺失，DNS 可能正在直连）` |
| 与记录不符，且没有 `dns_nat_output` 链 | `未生效（…新 DNS 不会被改写到 127.0.0.1:40）` |
| 与记录不符，有 `dns_nat_output` 链，或无法列出 | `未知（…）` |

2026-11-27 修订的首行为 `代理状态：已开启（WSL 全流量）`。

ON 时 `status` 另输出 `提示：` 行，说明 glibc 读法的影响而不算异常：glibc 没有找到可用的 nameserver、使用默认的 `127.0.0.1`；被阻断的 IPv6 nameserver 排在 IPv4 之前，或启用了 `rotate`，解析会先在它上面失败一次；第 3 个之后的 nameserver 不会被查询。2026-11-28 修订另有三种关于私网范围的提示，同样不改变退出码：

- `Windows 宿主机 <网关> 不在私网范围内：Windows 发起的连接的回包会进入 TUN、被拒绝`；
- `<子网>（<网卡>）不在私网范围内：与它之间的回包和本机发起的连接会进入 TUN`：记录的物理网卡、`xq-tun` 和 `lo` 以外的网卡上，不在 IPv4 私网范围内的子网（只看 IPv4）；
- `IPv4 转发已开启（例如 Docker）：容器和其他网络命名空间的流量与 DNS 不经代理（按设计）`：`net.ipv4.ip_forward` 为 1 时。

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
systemctl show xq-proxy.service --property=AmbientCapabilities,CapabilityBoundingSet,NeedDaemonReload,ExecStartPreEx,ExecStartPostEx,InvocationID
sudo cat /run/xq-proxyctl/core.json    # 2026-11-28 修订：核心启动记录
```

`xq-proxyctl` 标签记录启停结果（`attach completed: TUN routes and local DNS TCP/UDP 40 ready; resolver unchanged`，以及上文的 `on completed: …`、`off completed: …`、`boot-off completed: …`）、修复式开启、`boot-off refused: …`、默认 DNS 探测失败（修订 E 起同一条记录带上游探测和复测的结果）、控制器异常，以及 systemd 运行 `boot-off` 时的状态输出；核心的连接日志仍在服务 journal 中。除普通用户运行外，控制器的每次失败都记一条 `controller failed: …`，内容与终端报错相同，例如 `controller failed: Karing 172.21.32.1:4066 SOCKS5 握手失败：…；未改变网络`；不在宿主网络命名空间中的拒绝记为 WARNING `controller refused: …`（见“使用”）。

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

2026-11-28 起新增或改变的检查：

- 宿主：PID 1 必须是 systemd，安装器必须与 PID 1 在同一个网络命名空间（比较 `ns/net` 的设备号和 inode），否则拒绝，例如 `Not in the network namespace of PID 1: …`。防火墙和路由的检查看的是这个命名空间，systemd 也在其中启动代理。
- 源 `xq-proxy.service` 的 `ExecStartPre=`、`ExecStartPost=` 各恰好一次，分别为 `+/usr/local/sbin/xq-proxyctl prepare` 和 `+/usr/local/sbin/xq-proxyctl attach`（以 root，不带 `-`），否则报 `The archived core unit does not record and attach the core's start: …`。
- 安装并 `daemon-reload` 之后，除三种能力外还核对已加载的单元以 root 执行 `prepare`、`attach`，且 `NeedDaemonReload=no`；不符时报 `Unexpected core unit after daemon-reload (…)`。
- 保留优先级按族核对（IPv4 `18388`–`18395`、`18400`–`18402`，IPv6 `18388`–`18392`、`18402`），任何一条已有规则都拒绝，报 `Reserved policy routing priority is already in use (<族>: <优先级>; reserved: <范围>).`。
- 内核探测覆盖新的规则：防直连规则的地址区间集合、路由头和 IP 选项匹配；策略规则的 `iif`、`to`、`uidrange`、`ipproto`/`dport` 和 `unreachable`。
- 安装完成时的下一步提示改为 `Then use xq_proxystatus; run xq_proxyon only when ready to enable WSL-wide routing (public destinations through the TUN, private ranges direct).`。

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
sudo python3 -I upgrade.py --list       # 只读：列出升级备份与首次安装备份及其核验状态
sudo python3 -I upgrade.py --install    # 干净的 OFF 下备份、替换、验证；失败自动恢复
sudo python3 -I upgrade.py --rollback /var/backups/xq-proxy-before-upgrade-<UTC>-<8 位十六进制>
```

在安装本方案的普通账号下用 sudo 运行：`proxy.bash` 归 `SUDO_USER`，或用 `--user` 指定；`--root` 只用于离线测试。普通用户直接运行时只打印 `需要 root：…` 并返回 1。拒绝时先打印计划，再在 `不能升级（未改动任何东西）：` 之后列出原因和出路，返回 1；ON 时给出“先 OFF 再检查”的完整步骤。

`--check` 的前提，任何一项不满足都拒绝：

- 宿主：WSL2 内核、PID 1 是 systemd、与 PID 1 在同一个网络命名空间，否则报 `当前不在宿主（PID 1）的网络命名空间中：这里看到的开关、规则和路由不代表宿主；拒绝`。
- 源文件：四个受管文件和 `install.py` 都与 `WSL_TUN/SHA256SUMS` 一致（先在 `WSL_TUN` 执行 `sha256sum -c SHA256SUMS`）；源 `xq-proxy-boot.service` 是每次启动无条件恢复 OFF 的版本；2026-11-28 修订起，源 `xq-proxy.service` 的 `ExecStartPre=`、`ExecStartPost=` 必须各只设一次，为 `+/usr/local/sbin/xq-proxyctl prepare` 和 `+/usr/local/sbin/xq-proxyctl attach`，否则报 `源 xq-proxy.service 不是以 root 执行 prepare 和 attach 的版本（…）`。
- 已安装文件：每个都必须是已登记的发布版（`upgrade.py` 的 `RELEASES`，包括 2026-11-14、2026-11-15、2026-11-27、2026-11-28 和修订 A 至 F 的值，每次发布新修订时补登记），或已与源相同；其他内容视为本地修改，拒绝覆盖并给出 `diff -u` 命令。root 的文件必须属 root、只有 root 可写，`proxy.bash` 必须属该账号、组可写只允许其主组，都不能有 setuid、setgid、sticky 位，所在目录不经符号链接到达。缺少已安装文件同样拒绝（首次安装请用 `install.py`）。
- 核心与账号：`/usr/bin/sing-box` 属 root，是官方 1.14.4（含 `with_gvisor`）；`xq-proxy` 账号存在且 UID 不是 0。
- systemd：两个单元都已加载、来自 `/etc/systemd/system`、没有 drop-in；`xq-proxy-boot.service` 已启用，`xq-proxy.service` 没有设为自动启动。
- `/var/backups` 可用来存放备份。
- 干净的 OFF，独立于新旧控制器读取：没有 `/var/lib/xq-proxy/enabled` 和 `/run/xq-proxy-enabled`；核心单元为 `inactive` 或 `failed`，启动复位单元不在执行中；没有 `inet xq_proxy` 表；IPv4 优先级 `18400`–`18402`、IPv6 `18402` 上没有任何规则，IPv4 `18388`–`18395`、IPv6 `18388`–`18392` 上没有本功能形状的规则（2026-11-28 修订起 IPv6 `18400`、`18401` 上的规则不算残留：没有哪个修订在那里加过 IPv6 规则）；表 `20260` 为空；没有 `xq-tun`；zone `20262` 中没有任何连接（分为本功能的映射、本功能留下的其他连接和别人的连接，分别说明怎么处理）；resolver 不是旧版 TUN resolver；`state.json` 没有记录未完成的阶段（阶段为空或 `off`）。
- 新修订对本机的前提，用 `install.py` 的检查函数作用于新控制器：`ip_unprivileged_port_start` 大于 40；端口 40 空闲（被本功能运行中的核心占用时说明 OFF 后再检查）；新控制器按绝对路径调用的工具都在；有物理默认网关；`nft --check` 能载入新控制器的两种规则（表名改为 `xq_upgrade_probe_<pid>`）；临时 `unshare --net` 命名空间能容纳它的策略规则和常驻路由。2026-11-28 修订起还检查：新版本的 `xq-proxy.service` 给核心三种能力、以 root 执行 `prepare` 和 `attach`；只有新版本使用的优先级（IPv4 `18388`–`18395`、IPv6 `18388`–`18392`）上没有别人的规则，否则报 `IPv4 策略路由优先级 <优先级> 已被其他规则占用；新版本开启会拒绝（…）`，并说明先把它们移到其他优先级。

`--check` 只读，但会以 root 载入并执行新控制器和 `install.py` 的模块代码（`exec`；载入只定义常量和函数，不调用它们的 `main()`），取得最后一项检查，并运行只读探针：`nft --check`、临时 `unshare --net` 命名空间、`ss -H -l -n -t -u -p sport = :40`、`ip -j -4 route show table main`。这些代码只在源文件通过 `SHA256SUMS` 校验、且确有文件要替换时才执行。

`--install`（只在干净的 OFF 下）：

1. 把要替换的文件和 `state.json` 备份到新建的 `/var/backups/xq-proxy-before-upgrade-<UTC 时间>-<8 位随机十六进制>/`（目录 0700 root，副本 0600，逐个回读核对）；`manifest.json` 记录每个文件的路径、sha256、权限、属主、所属发布版和将要装上的 sha256。`state.json` 只备份，不恢复。
2. 再查一次干净的 OFF，并确认每个文件自检查以来没有变化。
3. 逐个原子替换：同一目录的临时文件写入后 `fchown`、`fchmod`、`fsync`，再 `os.replace`，并 `fsync` 目录。
4. 单元有变化时先 `systemd-analyze verify`，再 `systemctl daemon-reload`；systemd 中的单元比磁盘上的旧（`NeedDaemonReload=yes`）时也重载。2026-11-28 修订起，单元内容不变、只为权限或属主重写时也重载，计划中写明 `systemd：<单元> 内容不变、只改权限或属主，写入后仍执行 systemctl daemon-reload（systemd 按单元文件的修改时间判断它是否改动）`；`systemd-analyze verify` 只用于内容有变化的单元。
5. 验证：四个文件回读的 sha256、权限和属主；重载后单元正常、`NeedDaemonReload=no`、启动复位仍启用、核心单元不自启；2026-11-28 修订起再核对 systemd 此时加载的 `xq-proxy.service` 有核心的三种能力、以 root 执行 `prepare` 和 `attach`，输出 `已核对：systemd 加载的 xq-proxy.service 给代理核心所需的能力，并以 root 执行 prepare 和 attach`；新控制器的 `status` 退出 0；仍是干净的 OFF。

任何失败，以及 Ctrl-C、SIGHUP（终端关闭）和 SIGTERM，都按备份倒序放回已替换的文件（必要时再 `daemon-reload`），然后用放回的控制器检查状态；恢复开始后不再响应这些信号。输出无法显示（`| head`、终端已关闭）不影响升级和恢复，全部输出保存在备份目录的 `upgrade.log`。被杀死或断电而没有记下结果时，清单仍是 `backed-up`，下一次 `--install` 会补做验证，并给出这个备份的 `--rollback` 命令。`--install` 从不启停服务、从不执行 on/off，网络不变。

`--rollback <备份目录>`：只接受 `/var/backups` 下本工具建立的备份；校验清单格式、账号（UID、GID、主目录）、文件名与路径、副本 sha256、权限与属主（与 `--check` 同一规则）；升级之后又被改动的文件拒绝覆盖；只在干净的 OFF 下放回文件，必要时 `daemon-reload`，再用放回的控制器检查状态；`state.json` 保持现状，备份中的副本只供核对。回滚的输出写成备份目录中的 `upgrade.log`，覆盖安装时的记录，需要保留时先复制出来。回滚不检查新修订的前提（只有新修订使用的优先级、已加载单元的 `prepare` 和 `attach`）。回滚到 2026-11-27 或更早的控制器之后，IPv6 优先级 `18400`、`18401` 上别人的规则会让旧控制器的 ON 拒绝，直到移走它；`upgrade.py` 2026-11-28 修订起不再因这种规则拒绝，也不提醒。

升级成功后 `upgrade.py` 打印验收步骤，须在用户自己的终端执行。2026-11-28 修订起，标题为 `下一步请在自己的终端执行（开启后 WSL 发往公网的流量经过 TUN，私网地址直连；依赖本机网络的会话会受影响）：`；`proxy.bash` 有新内容时（2026-11-28 修订即如此），最前面多一步 `1. 新开一个 Bash 终端，或在本终端执行 source ~/.bashrc`（之前打开的终端里仍是旧版 `xq_proxy*` 函数），下面六步顺延为第 2–7 步（2026-12-04 修订 A 起为六步；2026-11-28 修订打印五步，OFF 在冷启动之前）：

1. `xq_proxyon`：应返回 0 并显示公网出口 IP。
2. `xq_proxystatus`：应返回 0，已开启，没有“检查异常”行，默认 DNS 探测成功。
3. `systemctl show -p MainPID --value xq-proxy.service` 记下核心 PID，再执行一次 `xq_proxyon`，PID 应不变。
4. 保持 ON（不要先 `xq_proxyoff`），在 Windows PowerShell 执行 `wsl --terminate <发行版名>` 完整重启发行版（或 `wsl --shutdown` 冷启动 WSL 虚拟机），重新进入后先不要 ON：`xq_proxystatus` 应为 OFF，`sudo journalctl -b -t xq-proxyctl --no-pager` 中应有一条 `boot-off completed: … controller <新控制器 sha256 的前 12 位>`（前缀见“ON 与 OFF 的顺序”：修订 F 为 `controller 2286fa54b7c1`，修订 E 为 `controller b326a0d8d087`，修订 D 为 `controller 51cacb56db50`，修订 C 为 `controller 072373a8e6c1`）。
5. `xq_proxyon`，然后 `xq_proxystatus`：应返回 0，已开启，默认 DNS 探测成功。
6. `xq_proxyoff`，然后 `xq_proxystatus`：已关闭，没有残留。

2026-12-11 原机器从 2026-11-28 修订直接升级到修订 F（America/Los_Angeles 时间），由用户在自己的终端执行，顺序与“2026-12-10 修订 E”的部署步骤相同，另在 `--install` 之后执行 `source ~/.bashrc`（`proxy.bash` 有变化）：07:15:43 由 2026-11-28 控制器 OFF，状态为干净的 OFF；`--check` 直接通过，计划是替换控制器（`a744affb…` → `2286fa54…`）、`xq-proxy.service`（`0014f835…` → `db2771ef…`）和 `proxy.bash`（`b581cc3e…` → `1a42807a…`），启动复位单元不变，需要 `daemon-reload`；07:16:00 `--install` 把被替换的三个文件备份到 `/var/backups/xq-proxy-before-upgrade-20261211T151600Z-aa47182a/`，验证通过，打印 7 步验收步骤。`host-accept.py --expect off` 13 条 PASS，`check` 为 3；07:16:24 第一次 ON 完成（`on completed: …; controller 2286fa54b7c1`），`host-accept.py --expect on` 22 条 PASS，`check` 为 0；ON 状态下 `wsl --shutdown`，虚拟机冷启动，07:17:35 记 `boot-off completed: … (0 rules, 0 routes, guard table absent, core not running); controller 2286fa54b7c1`，重新进入后为 OFF，07:18:19 再 ON，22 条 PASS。验收步骤中的重复 ON（PID 不变）和最后的 OFF 没有做，`--rollback` 没有执行。`upgrade.py --list` 列出三个升级备份（这次的为 `2026-11-28 → 2026-12-10 修订 F`，结果 `installed`）并返回 1：有无法核验的条目时它返回 1，原机器的 `/var/backups` 中另有三个 2026-11-13、2026-11-14 手工部署留下的目录（`xq-proxy-before-deploy-…`、`xq-proxy-before-default-off-…`、`xq-proxy-before-dns-reliability-…`），名称既不属于升级备份也不属于首次安装备份，被列为“未知 xq-proxy 条目”。经过和只读核对见部署记录的“2026-12-11 原机器升级到修订 F 与验收”。

2026-11-28 修订在原机器上的部署顺序如下，从 2026-11-27 修订干净的 OFF 升级，**2026-11-29 已由用户在自己的终端按此执行**，输出与预期一致（见本节下文和部署记录的“2026-11-29 部署与验收”）。按原机器写出的命令和预期输出见部署记录的“2026-11-28 修订（2026-11-29 部署到本机）”。与下面 2026-11-28 那次一样，整套步骤由用户在自己的终端执行，不要在依赖本机网络的会话里执行；OFF 期间经代理的连接会断开：

```bash
cd <仓库>/WIKI/WSL_TUN && sha256sum -c SHA256SUMS      # 只读：源文件是已审阅的版本
xq_proxyoff                                           # 改动网络：由 2026-11-27 控制器恢复普通网络
xq_proxystatus                                        # 应为已关闭，没有“检查异常”行
sudo python3 -I scripts/xq-proxy/upgrade.py --check     # 只读
sudo python3 -I scripts/xq-proxy/upgrade.py --install   # 改动已安装文件，不改网络
source ~/.bashrc                                      # 或新开一个 Bash 终端：换用新版 xq_proxy* 函数
xq_proxyon                                            # 改动网络：新控制器第一次 ON
```

按版本表，`--check` 的计划应为替换控制器（`13d56595…` → `a744affb…`）、`xq-proxy.service`（`bb58a34d…` → `0014f835…`）和 `proxy.bash`（`7497fe2c…` → `b581cc3e…`），启动复位单元不变，需要 `daemon-reload`；2026-11-29 宿主上的 `--check` 给出的正是这个计划。然后接着做上面验收步骤中 `xq_proxyon` 之后的几步（那次的 `upgrade.py` 是 2026-11-28 修订，打印六步：第 1、2 步就是这里的 `source ~/.bashrc` 和 `xq_proxyon`，其余为第 3–6 步；上面列出的是 2026-12-04 修订 A 起的步骤），并另外核对：

- `xq_proxystatus` 首行为 `代理状态：已开启（公网经代理；私网直连）`，返回 0。
- `systemctl show xq-proxy.service --property=ExecStartPreEx,ExecStartPostEx,NeedDaemonReload`：`prepare` 和 `attach` 两项都带 `flags=privileged`，`NeedDaemonReload=no`。
- 私网直连：ON 时普通进程直接到达 Windows 宿主，例如访问 Windows 上的某个服务，或 `ping -c1 172.21.32.1`（没有回应时先在 OFF 下确认 Windows 是否回应 ping）。`sudo nft list chain inet xq_proxy output` 中第 11 条 `meta skuid != 999 ip daddr @lan_v4 counter accept` 的计数随之增加。
- Windows 发起的连接：ON 时在 WSL 中运行 `python3 -m http.server 8000 --bind 0.0.0.0`，在 Windows PowerShell 执行 `curl.exe http://<WSL eth0 IP>:8000/`（地址见 `xq_proxystatus` 的 `当前 WSL IP：` 一行），应有应答，最后一条 reject 的计数不增加。
- 公网仍经代理：`xq_proxyon` 显示的 `公网出口 IP：<代理出口 IP>` 是代理的出口，不同于 `xq_proxyoff` 显示的 `直连出口 IP：…`。
- DNS 仍经入口：`默认 DNS 连通性：成功`，`sudo conntrack -L -f ipv4 --zone 20262` 中的查询改写到 `127.0.0.1:40`。

2026-11-29 原机器按上面的顺序执行（America/Los_Angeles 时间）：约 00:32:54 由 2026-11-27 控制器 OFF，状态为干净的 OFF；`--check` 给出上面的计划，直接通过；00:33:05 `--install` 把被替换的三个文件备份到 `/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9/`，输出与部署记录预测的逐行一致，下一步从 `新开一个 Bash 终端，或在本终端执行 source ~/.bashrc` 开始。`source ~/.bashrc` 之后 00:33:17 第一次 ON 完成（`on completed: …; controller a744affb0ad6`），状态健康。00:34–00:40 Claude 做了只读核对和私网直连的 `ping`，00:40–00:46 用户做了其余几步：重复 ON 时 MainPID 不变；从 Windows 访问 WSL 内的服务得到 200；新函数的 `xq_proxyoff` 返回 0，之后为干净的 OFF；再次 ON 之后在 ON 状态下重启，这次是虚拟机冷启动，本次启动的日志为 00:44:37 的 `boot-off completed: …; controller a744affb0ad6`，重新进入后为 OFF，再 ON 健康。附加核对中 `prepare`、`attach` 都带 `flags=privileged`、`NeedDaemonReload=no`，`ping` 之后第 11 条计数增加，`公网出口 IP：<代理出口 IP>`，`默认 DNS 连通性：成功`；Windows 访问之后最后一条 reject 的计数和 zone `20262` 中的映射没有记录。重启之后没有做指南第 9 节的 OFF 联网检查和第二终端检查，`--rollback` 没有执行。

2026-11-28 从 2026-11-14 版本部署 2026-11-27 修订时的顺序如下（已由用户在自己的终端按此执行，验收通过，见部署记录的“2026-11-28 部署与验收”）。其中 `xq_proxyoff`、`--install` 和 `xq_proxyon` 会改动宿主（网络或已安装文件），整套步骤必须由用户在自己的终端执行，不要在依赖本机网络的会话里执行；OFF 期间经代理的连接会断开：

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

2026-11-28 原机器按上面的顺序执行（America/Los_Angeles 时间）：旧控制器的 OFF（02:18:16）没有在 zone `20262` 中留下连接，`--check` 直接通过，计划同样是替换控制器和 `xq-proxy.service`、另两个文件不变、需要 `daemon-reload`；02:18:37 `--install` 把被替换的控制器和 `xq-proxy.service` 备份到 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252/`，`daemon-reload` 后验证通过，输出 `升级完成：代理保持 OFF，网络和服务没有改动。`；02:18:44 第一次 ON 和随后的 `status` 正常（验收第 1–2 步）。第 3–5 步和指南第 9 节的检查在 03:17–03:23 完成，第 5 步按上一段的顺序从 ON 重启。`wsl -l -v` 中只有这一个发行版在运行，但重新进入后 `boot_id` 不变，WSL 虚拟机没有重启：按此推断，`boot-off` 清除的是 ON 留在内核中的规则和路由（停止期间无法列出），`journalctl -b` 同时列出 2026-11-27 19:58:40 旧控制器那一条（不带后缀）。新控制器在虚拟机冷启动（内核干净、ON 标记仍在）后的 `boot-off` 还没有观察过（当天 16:26 虚拟机冷启动后观察到了，见本文开头）；`--rollback` 没有在宿主上执行过。第二终端检查由 Claude 在新的交互式 bash 中复现，不是用户执行的。

## 测试

以下命令在本目录运行，需要 Python 3.11 以上（测试用到 `enterContext`；在 3.10 上 `test_upgrade.py`、`test_install.py` 大量报错，2026-12-07 核对）。只有带 `sudo` 的两条以 root 运行；所有网络对象只建在新建的一次性网络命名空间中，不改动宿主网络，在宿主的网络命名空间中运行会被拒绝。

| 套件 | 命令 | 结果（2026-12-10 修订 F；括号中为修订 E） |
| --- | --- | --- |
| 控制器离线回归 | `python3 -I -B test_dns_reliability.py` | 203 项 OK（修订 E 215 项：删去构造 2026-11-28 之前状态、断言迁移或调用删掉的函数的 25 项，新增 13 项，其中 2 项钉住有意的变化，其余按现在的形态覆盖删去的用例仍走到的路径和保留的代码；把旧 `18402` 当作本功能残留的用例就地改用现在形态的规则） |
| 升级工具离线演练 | `python3 -I -B tests/test_upgrade.py` | 102 项 OK（与修订 E 相同；发布表的两项登记修订 E、F） |
| 安装器写入演练 | `python3 -I -B tests/test_install.py` | 28 项 OK（与修订 E 相同；`install.py` 自带旧版 TUN resolver 的识别之后结果不变） |
| `proxy.bash` 离线测试 | `python3 -I -B tests/test_proxy_bash.py` | 8 项 OK（含 `--local`、`--quick`、`--fingerprint` 分发校验） |
| 宿主验收脚本离线测试 | `python3 -I -B tests/test_host_accept.py` | 61 项 OK（与修订 E 相同） |
| 包级与路由，rootless | `unshare --user --map-root-user --net python3 -I -B tests/netns-check.py` | 39 条 PASS，1 条 SKIPPED（`exercise` 需要两个真实 UID），退出码 0（修订 E 40 条；删去入口迁移 1 条，旧 `18402` 一段改为核对它算别人的规则） |
| 包级与路由，root | `sudo unshare --net python3 -I -B tests/netns-check.py` | 47 条 PASS（全部组），0 条 SKIPPED，退出码 0（2026-12-10 由 Claude Code 以 `sudo` 运行；修订 E 48 条，删去同上 1 条） |
| 升级工具对真实内核，rootless | `unshare --user --map-root-user --net python3 -I -B tests/test_upgrade.py --netns` | 7 项 OK，其中 1 项跳过（与 `/proc/1/ns/net` 的比较需要 root；与修订 E 相同） |
| 升级工具对真实内核，root | `sudo unshare --net python3 -I -B tests/test_upgrade.py --netns` | 7 项 OK（修订 C，2026-12-09 由用户运行；修订 D、E、F 没有改它） |

修订 F 的验证（2026-12-10）：见上文“2026-12-10 修订 F”中“行为不变”的证据。

修订 E 的验证（2026-12-10，`workpcchris`，由 Claude Code 运行；root 的一行经 `sudo` 在新建的网络命名空间中运行，没有改动宿主网络，也没有运行已安装的控制器）：离线和命名空间测试见上表，新增的 26 项中，修复第一轮审查意见时补的 11 项在修复前的代码上失败。命名空间新增的一组在真实内核上核对 `check()` 的判定（rootless 和 root 都运行）：控制器装上并记录的防直连规则和它的只阻断形态都判 1，规则的计数器变化之后也是（摘要按不带状态的列表计算）；插入一条 accept 或往私网集合里加一个公网地址，判 2 并有 `说明：` 行，同时应用 UID 发往公网的数据报确实从物理网卡发出；清空 `output` 链也判 2、有 `说明：` 行，而数据报仍出不去（`policy drop`，即说明里的例子）；清空规则集判 2；OFF 判 3，其间没有默认 DNS 探测，也没有以核心账号运行任何东西，留下只阻断规则时为第二种结果行。变异测试：对最终控制器逐处改坏 64 处（`check()` 的判定边界、两次核实、`__main__` 的结果行、上游探测的发出条件、时限、复测与 MainPID 的判断、跳过条件），每处单独一份副本，全部有测试失败；脚本和结果在 `/home/wsl/xq-verify/reve-mut/`。审查：第一版实现经独立代理批评，3 条必须改（默认 DNS 探测没有发出查询时不对照；上游探测用与默认 DNS 相同的 4 秒并复测；卡住的核心用 `systemctl restart` 而不是 OFF 再 ON）、8 条应当改，除 1 条改由复测处理外都照做；最终实现又经一个没有看过它的代理对抗审查：没有必须改的问题，`check` 的 0 和 1 只在防直连规则两次核实为记录中的形态时给出，异常、竞态和没有完成的路径都是 2；它另做的 38 个变异中 33 个被测出，1 个等价，其余 4 个是测试缺口（第一次默认 DNS 探测期间核心被重启、选路前提中的“表 main”、时间用完而没有发出查询、`status check` 这类误用），补成子测试后都被测出（它的变异脚本和结果在 `/home/wsl/xq-verify/reve-mut/review/`）；它指出的 4 处文档不准确已改正，判断行在 WSL 系统时间不准或本机防火墙拦截时的措辞写进了上文的局限。宿主上没有运行：上游判断在真实故障下的表现、真实 systemd 的 MainPID 读数和 `check` 在真实 OFF 残留上的两种结果行，留待部署后由用户验收。

修订 D 的验证（2026-12-09，`workpcchris`，由 Claude Code 运行；root 的一行经 `sudo` 在新建的网络命名空间中运行，没有改动宿主网络）：离线和命名空间测试见上表。变异测试：手工逐处改坏 29 处（`upgrade.py --list` 10 处、`install.py` 3 处、控制器 14 处、`xq-proxy.service` 2 处），每处单独一份副本，全部有测试失败；第一轮存活的 1 处（有核心运行时把它的 TUN 当作别人的）补了 1 项子测试。变异脚本和结果在 `/home/wsl/xq-verify/revd-mut/`。独立代理在 `umask 0000` 沙箱下重跑全部离线套件并逐行复核改动文件与本机配置，未发现代码缺陷。另在本机核对了第 17 条的两种写法（临时单元，`-c stdin` 时 `SIGHUP` 不重载、`-c /dev/stdin` 时照样重载）、第 22 条的新探测（经 Karing 对真实上游）和第 19 条（见“防直连规则”的源路由一段）；当日 19:06 用户部署到 `workpcchris` 后，完成 OFF 13 条、ON 22 条 PASS、真实单元 `SIGHUP`（核心记 `reload service: decode config at stdin`，`MainPID 94202` 不变，之后 ON 验收的选路仍经 `xq-tun`）及冷启动 `boot-off`（`controller 51cacb56db50`）验收。

修订 C 的验证（2026-12-09，`workpcchris`；root 的两行由用户运行，其余由 Claude Code 运行，没有 root）：rootless 的 `netns-check.py` 仍为 39 条 PASS、1 条 SKIPPED，修订 C 没有改它。第 13 条另在 rootless 命名空间中对真实内核做了实验（不是仓库中的测试，脚本和输出在 `/home/wsl/xq-verify/revc/`）：真实的 `off()` 作用于无法读取的 `state.json`，同时一个进程不停发送 DNS 查询，OFF 开始时有约 840 条映射；账号存在、账号缺失、没有默认路由三种情形，修订 C 都返回 0，规则表、保留优先级的规则、表 `20260` 的路由和 zone `20262` 都清空，`upgrade.py` 的 `kernel_residue()` 为空；同样条件下修订 B 有两种情形返回 1，留下规则表、规则和路由（修订 B 的失败与查询速率有关，账号存在那种情形这次碰巧成功）。`host-accept.py --expect on` 在修订 B 仍运行时只读执行：22 条 PASS，防直连 TCP 一行为 `SO_BINDTODEVICE：EHOSTUNREACH No route to host（0.0s）；本机拒绝（ICMP 3/13 来自 172.24.41.203），eth0 上没有 1.1.1.1 的邻居条目`。

变异测试（修订 C）：手工逐处改坏 36 处（控制器 10 处、`upgrade.py` 17 处、`host-accept.py` 9 处），每处单独一份副本；35 处都有测试失败，1 处是等价变异（`rejected` 中对 ICMP 发送方的比较：发送方不是本机的 ICMP 在前面已记 FAIL）。第一轮有 5 处存活，补了 4 项测试：删除改写链后仍能列出时停止 OFF、改名前被中断不留临时文件、回滚期间文件被改时记录不收尾、读不出的文件不把记录当作“已被改动”。变异脚本和结果在 `/home/wsl/xq-verify/revc-mut/`。独立代理对抗审查未发现生产代码缺陷，检出并修复了 `test_dns_reliability.py` 新增 `upgrade_view()` 在非 `0022` `umask` 下未显式 `chmod` 模拟目录的 1 处测试环境问题。

2026-11-27 修订的测试（历史记录）：每次运行之后核对宿主，网络接口仍是 `lo`、`eth0`、`xq-tun`、`dummy0`（`dummy0` 早于这些运行，见下文），策略规则不变（仍是当时已部署的 2026-11-27 修订的规则），仓库中没有 root 所有的文件。2026-11-27 修订的最终文件的结果：离线回归 145 项、升级演练 65 项、安装器演练 14 项 OK；`netns-check.py` rootless 22 组 PASS（连跑 3 次，5 个需要多个真实 UID 的 DNS 组跳过），root 27 组 PASS（连跑 2 次）。

`test_dns_reliability.py` 只用临时文件和模拟命令层：模拟内核只应答控制器应发出的绝对路径命令，不运行任何进程；socket、子进程和 syslog 都被替换，不联网、不写 journal、不碰宿主配置。例外只有三类，都不改动宿主：导入隔离的用例真的运行 `/usr/bin/python3`，普通用户运行的用例以当前账号运行控制器（停在 root 检查），安装器的路由探针在无特权的临时命名空间里真实执行。第一个参数可以给出另一份控制器的路径。它覆盖 2026-11-15 的“先证明后改动”和旧 DNS 备份用例，以及 2026-11-27 的修复式开启、规则记录与来源、`attach` 的等待、常驻黑洞、只删自有规则和路由、核心健康时不重启、特权入口与监听归属（含伪造的进程名和 cgroup 路径）、入口迁移、以重新列出为准的删除、zone 归属与清扫、OFF 中断后的 ON、`boot-off` 的 `SystemState` 判定、完成事件的控制器标识、控制锁、glibc 读法、`status` 退出码、普通用户运行，以及命令环境：这类用例真的运行 `/usr/bin/python3`，证明当前目录和 `PYTHONPATH` 中的 `socket.py` 不会被导入。以 root 运行时，需要普通账号的个别用例跳过。2026-11-28 修订新增：`prepare` 的记录，`attach` 只为 `prepare` 记下的这次启动附加路由，ON 只在 `attach` 确认之后完成（记录读不了时也不完成），已加载单元以 root 执行 `prepare` 和 `attach`，只管理宿主网络命名空间，私网范围的提示，旧 `18402` 由 ON 替换、`attach` 从不替换，先判定所有规则再改动、改动后不是本功能的规则即拒绝，按 `ip` 的显示识别新规则，修复式开启在没有本次核心启动的加载记录时也重启核心。修订 F 删去入口迁移、旧 DNS 备份和旧 `18402` 替换的用例，新增旧 `18402` 算别人的规则、旧版 TUN resolver 按普通 resolver 对待的用例。

`tests/netns-check.py` 拒绝在宿主网络命名空间或不是只有 `lo` 的命名空间中运行，开头打印所测控制器和自身的 sha256 以及运行模式。它把控制器的文件路径（状态、resolver、配置、运行期标记、锁目录）全部重定向到临时目录，systemctl 为替身（不启停任何单元），事件只记在内存。命名空间内用本目录控制器装真实规则和路由：控制器的 `on()` 只走到拒绝为止，`prepare()` 和 `attach()` 按核心单元运行它们的方式调用（含核心启动记录；替身 systemctl 显示的已加载单元以特权执行 `prepare`、`attach`，与本目录的单元相同），不启动核心，其余直接调用控制器的函数（装规则、加删路由、清理映射等）；控制器的 `main()` 和其中的宿主命名空间检查不在测试范围内。Windows 宿主（Karing）、局域网主机和容器的替身各在自己的命名空间里，经 veth 相连。2026-11-28 修订起只建 veth、网桥和 TUN 三种接口，建第一个接口之前核对三者的驱动都已内建（`modules.builtin`）或已加载（`/proc/modules`），并打印一行 `links: veth (built in), bridge (loaded), tun (loaded)` 之类的结果，否则拒绝：首次使用时自动加载的模块可能在初始命名空间里建出自己的设备（dummy 模块的 `dummy0`），以前的版本用 dummy 接口代替物理网卡，现在改用 veth。两种拓扑：Windows 宿主在私网范围外（`198.18.0.1/24`），只用于核心连接标记的规则和严格 `rp_filter` 这两项只在那里才起作用的内容；接近 WSL NAT 网络的拓扑，Windows 宿主为 `172.21.32.1/20`（另有地址 `172.21.32.9`），本端为 `172.21.40.2/20`，其后有局域网主机 `192.168.77.5` 和公网地址 `203.0.113.10`。每组通过输出一行 `PASS:`，覆盖：没有 TUN 时规则和常驻黑洞的路由结果（绑定物理网卡时内核按 on-link 发出）；`attach` 等待真实 TUN 的地址和启用、先关 IPv6（这一组的替身核心在建好 TUN 约 0.6 秒后才启用它；原机器上核心启用 TUN 早于 `attach` 关闭 IPv6，见“防直连规则”）；TUN 消失后黑洞和规则保留；`attach` 拒绝被清空的链、被删的表和只阻断规则；严格 `rp_filter`；OFF 只删本功能的规则和路由；清空规则集或链后的修复式开启；核心连接的收尾包、迟到数据报的 ICMP 和核心只能到达 Karing；TCP DNS 由任一端先关闭都不留 reject 和 LAST_ACK；入口回包只认核心 UID、无监听时立即拒绝；入口归属；映射清理和 zone 归属；只阻断形态留下的连接；特权入口；`attach` 按核心单元的方式运行时的核心启动记录，以及旧形态的 `18402` 算别人的规则（修订 F 起：ON 拒绝，OFF 保留；修订 E 及以前核对的是它被 `attach` 拒绝、由 ON 替换，另有入口迁移一组）。原来的转发组由下面的新组取代，新组都在接近 WSL 的拓扑中运行，都有去掉相应规则的对照组：

- `lan_direct`：普通进程经物理网卡直达 Windows 宿主（两个地址）和局域网主机，不进 TUN；公网目的进 TUN，TUN 不在时止于黑洞（`EINVAL`），从不经物理网卡；核心的 socket 只到 Karing；发往私网 resolver 的 DNS 改写到入口应答，TUN 不在时由 DNS 规则送进黑洞；删除防直连规则表之后，这两条规则仍让 DNS 留在 TUN 或黑洞，对照组没有它们时 DNS 直达局域网主机。
- `windows_initiated`：ON 时 Windows 宿主连接本端的服务，TUN 在与不在、`rp_filter` 宽松与严格：双向数据、任一端先关闭都不留 LAST_ACK 和重传、UDP 往返和 ICMP echo，没有 reject。对照组：没有无 socket 的私网放行时 Windows 一侧停在 LAST_ACK；没有私网规则时服务的 SYN-ACK 进 TUN，TUN 不在时 Windows 的 SYN 通不过反向路径检查。
- `docker_bridge`：类 Docker 网桥 `172.17.0.0/16` 上两个容器（各在自己的命名空间），伪装和发布端口写在测试自己的 nft 表里（从不用 iptables），`ip_forward=1` 只在测试命名空间中设置，`bridge-nf-call-iptables` 只读取。ON 时容器的流量（包括发往公网 resolver 的 DNS）伪装后经物理网卡发出，从不进 TUN；发布端口可用；容器之间互通；容器发往 WSL resolver 的 DNS 在本机应答、不被改写，本机自己的仍被改写；本机直达容器；容器从本机的 ICMP 错误得知 1280 上行的路径 MTU（只有无 socket 的私网放行放出它）；容器连不到核心 UID 的监听；`lan_notes()` 报告转发和私网范围外的网桥子网。“网桥上的 IPv4 经过 inet forward 钩子、policy drop 的 forward 链会挡住容器”这一对照只在 `bridge-nf-call-iptables` 为 1 时运行，否则打印 SKIPPED。
- `ipv6_lan`：物理网卡上的 IPv6：内核自发的 RS、NS、MLD 由无 socket 的 IPv6 私网放行放出，不被拒绝；普通进程经链路本地地址和 ULA（只靠 `fc00::/7` 的规则留在主表）到达 Windows 宿主；公网 IPv6 即使有默认路由也不可达；IPv6 DNS 被路由拒绝；核心的 socket 被拒绝；没有 IPv6 进 TUN。
- `source_route`：非核心发往公网、以私网为第一跳的源路由数据报（uid 0 发出的 IPv4 LSRR 和 SSRR，应用 UID 发出的 IPv6 段路由头）在私网放行之前被第 8–10 条拒绝（`EPERM`），不经物理网卡发出；对照组去掉这三条后，同样的数据报经私网放行从物理网卡发出。修订 D 起 root 运行时另以应用 UID 设置 LSRR、SSRR：断言 `setsockopt` 阶段就被拒绝（`EPERM`），去掉三条规则的对照组同样如此，结果中分开标明 `option` 阶段和 `send` 阶段。

表丢失的情形都用 `nft delete table inet xq_proxy` 模拟。root 模式另跑 5 组需要不同真实 UID 的 DNS 组（所有应用 UID 的 TCP/UDP DNS、客户端源端口 53、核心 UID 没有旁路、源端口复用不继承映射、同一 UDP socket 经 ON → 关闭阶段 → OFF → ON 的切换、本地入口或 TUN 丢失时保持防直连），并只在非 root 辅助进程绑定入口的瞬间临时降低命名空间的 `ip_unprivileged_port_start`。需要 `/usr/sbin/ip`、`/usr/sbin/nft`、`/usr/sbin/conntrack`、`/usr/bin/ss` 和 `/usr/bin/setpriv`。2026-11-27 修订的版本首次运行时可能因自动加载 dummy 模块在宿主留下一个未启用、无地址的 `dummy0`（不影响流量，WSL 虚拟机重启后消失）：原机器 2026-11-27 17:40 出现过，19:58 的完整启动后消失，之后再运行测试又出现；2026-11-28 只重启了发行版、虚拟机没有重启，它仍在。2026-11-28 16:26 的虚拟机冷启动之后它消失了；随后一次无特权的网络命名空间实验（不是本测试）自动加载 dummy 模块，又建出了它（未启用、无地址、无路由），2026-11-29 00:44 的虚拟机冷启动之后它消失了。2026-11-28 修订的测试不建 dummy 接口，驱动没有内建或加载时拒绝，不会再因建接口自动加载模块。原本没有时也可以删除它：`sudo ip link del dummy0` 会改动宿主的网络接口，须由用户在自己的终端执行。

`tests/test_upgrade.py` 给 `upgrade.py` 一个临时根目录（`--root`）和模拟宿主：内核对象、systemd 和控制器的 `status` 在内存中应答，其他命令使测试失败。它从 2026-11-14、2026-11-15 两种布局演练 `--check`、`--install`、`--rollback`、信号与中断、断开的管道和未完成的升级，比较前后整棵目录；本目录的 `install.py` 写进每个源目录及其 `SHA256SUMS`，`install.py` 的检查照常运行；并用控制器自己的 `own_flow()` 交叉核对 `zone_kind()`。`--netns` 只在新建的网络命名空间中运行（除 `lo` 外有任何接口即拒绝），对真实的 ip、nft、conntrack 演练残留探测和 `--install`/`--rollback`；命名空间是否会被当成宿主只能在 root 形式下核对，rootless 时该项跳过并说明原因。2026-11-28 修订新增：模拟 systemd 按单元文件的 inode 和修改时间判断 `NeedDaemonReload`，只为权限或属主重写的单元也重载一次；源单元和 systemd 已加载的单元都要以 root 执行 `prepare`、`attach`（没有 `prepare` 的 2026-11-27 单元被拒绝）；`RELEASES` 列出每个发布的修订；新规则按 `ip -j rule show` 的显示识别（`--netns` 在真实内核上核对）；IPv6 `18400`、`18401` 上的规则算别人的，不算残留；只有新修订使用的优先级上有别人的规则时拒绝；宿主命名空间按设备号和 inode 判断；`proxy.bash` 有新内容时下一步从新开 Bash 开始。

`tests/test_install.py` 把 `install.py` 的根目录移到临时目录树，在每个关键时刻重放同账号进程的竞态（新文件一出现就换成符号链接、root 刚建好的 `~/.config/xq` 换成链接、检查 `.bashrc` 时把它换成链接等），证明家目录以外没有任何变化，也没有按路径执行 chmod 或 chown。2026-11-28 修订新增：附带的单元和 systemd 已加载的单元都以 root 执行 `prepare`、`attach`，安装器接受的已加载单元也是控制器的 ON 接受的；`read_sources()` 在安装任何东西之前拒绝不符的单元；PID 1 先于其他检查核对，另一个网络命名空间在看任何东西之前就被拒绝；每个族按控制器在该族保留的优先级核对；安装器里复制的函数与控制器的相同。

`tests/test_proxy_bash.py`（2026-11-28 新增）每项都启动一个空环境的 bash（`--noprofile --norc`，`PATH` 只有替身目录），载入 `proxy.bash` 后调用一个函数：替身 `sudo` 只记下命令、按测试设定退出，替身 `curl` 按测试设定应答每个查询站点，不运行控制器，也不联网。它核对：OFF 成功后打印 `直连出口 IP` 并返回 0，两个站点都失败时只在 stderr 说明，仍返回 0，回答不是 IPv4 地址的站点被跳过；OFF 失败时返回 1、不查询；`xq_proxyon` 的行为不变；`xq_proxystatus` 原样返回控制器的退出码，带 `--local`、`--quick`、`--fingerprint` 以外的参数时打印用法、返回 2（2026-11-28 新增时不接受任何参数）；带参数的 `xq_proxyoff` 什么都不运行；控制器成功时清除代理环境变量，失败时保留。

审查（2026-11-27 修订）：四轮独立审查（生命周期、泄漏与安全、部署与升级、测试充分性）没有发现直接泄漏；23 条发现（0 条 critical/high、2 条 medium、16 条 low、5 条 nit）和复审追加的 7 条都已处理，代码缺陷有修复前会失败的测试，只缺测试的几条用变异体证明新测试有效。这些测试都不能替代宿主 ON/OFF、新会话和重启验收；2026-11-27 修订的宿主验收 2026-11-28 在原机器完成，范围见本文开头的“验证状态”。宿主上没有走过、只由这些测试覆盖的有：干净 OFF 下被拒绝的 ON、修复式开启、入口迁移、`boot-off` 拒绝、规则集被清空后的行为、入口回包规则真正丢包、其他 UID 借不到核心连接标记、`--rollback`，以及普通用户运行时的一行提示。

审查（2026-11-28 修订）：设计经四个角度的审查（失败关闭、网络、生命周期、可行性与测试），46 条发现（2 条 blocker、26 条 should-fix、18 条 nit）都并入了第二版设计；实现经三个角度的审查（控制器、安装与升级、测试充分性），10 条发现（3 条 should-fix、7 条 nit）都已处理。变异测试的 91 个变异体杀死 89 个，存活的两个（`install_routes()` 改动后重新列出的核对、`on()` 遇到读不了的记录）都补了测试。2026-11-28 修订于 2026-11-29 部署到原机器：宿主 ON/OFF、重启（虚拟机冷启动）和“升级已有安装”中的大部分附加核对已经做过；没有做的和只由测试覆盖的部分见本文开头 2026-11-28 修订的验证状态。

### 2026-11-15 修订的验证（历史记录）

2026-11-15 修订另在无特权的一次性网络命名空间（`unshare --user --map-root-user --net`，只映射一个 UID）中对真实内核做过一次演练，没有接触宿主网络。真实执行的是控制器的 `on`、`off`、`status`、`attach`，以及它们发出的 `ip`、`nft`、`ss`、`conntrack` 和 `sing-box check` 命令；systemd、核心进程和 Karing 用替身，专用核心 UID 用参数代替（把唯一的 UID 当作核心，或当作应用）。演练内容：干净 OFF 的 ON 在端口拒绝连接、无应答、不是 SOCKS5、核心拒绝配置、resolver 只有 IPv6 时，nft 规则集、策略路由、状态文件前后一致；通过预检的 ON 的命令顺序；重复 ON 握手失败时防直连表不变、握手成功时穿过已安装的防直连规则；带失效旧备份的 OFF、`boot-off` 和重复 ON；以及当时“nftables 规则集被整体清空”一节所述的现象。演练脚本和输出没有纳入仓库。需要多个 UID 或真实 systemd 的部分——不同用户之间的隔离、真实 unit 的启动与自动重启、宿主 ON/OFF——不在其中，仍以 `tests/netns-check.py` 和宿主验收为准。2026-11-15 已以 root 运行当时的 `tests/netns-check.py`（WSL_TUN 与 VPS_TUN 两份），5 组均为 PASS；真实 unit 与宿主 ON/OFF 当时待部署后验收；这一修订最终没有部署，已被 2026-11-27 修订取代，后者的宿主验收见本文开头的“验证状态”。2026-11-27 复核：仓库中 2026-11-15 修订的离线套件 77 项全过；同一套件对原机器的部署版运行时 35 failures + 11 errors，全部落在 2026-11-15 专属用例上，与当时“这些用例对 2026-11-14 版本的控制器运行时会失败或报错”的说明一致。

## nftables 规则集被整体清空

防直连和 DNS 接管都在 `inet xq_proxy` 一张表里。控制器只增删这张表，但管不了别人清空整个规则集：

- `nft flush ruleset` 删除所有表，包括本表。
- `nftables.service` 的 `ExecStop` 是 `nft flush ruleset`：单元已启动时，停止它（包括 `restart` 的停止阶段）就会清空，与配置文件内容无关。
- `nftables.service` 的 `ExecStart` 和 `ExecReload` 是 `nft -f /etc/nftables.conf`：`start`、`reload`、`restart` 是否清空，取决于该文件是否含 `flush ruleset`。Ubuntu 默认文件含这一行，原机器即如此（2026-11-15 核对时该单元在原机器上未启用、未启动，2026-11-27 核对时仍未启用）；自己维护、不含 `flush ruleset` 的配置文件被加载时不会删除本表。

ON 期间本表被清空后的结果（2026-11-28 修订，按代码和 `tests/netns-check.py` 的结果）：

- 公网：未绑定设备的 IPv4 在核心存活期间仍按策略路由进入 TUN，核心停止、TUN 消失后止于常驻黑洞，不经主路由表直连（不变）；IPv6 仍不可达。
- 私网地址照常直连，与 ON 时相同（按设计）。核心 UID 的 socket 经 `18401` 查主表，没有防直连规则时可以到达任何地址（2026-11-27 修订也是如此）。
- DNS：本机发出的 53 端口 IPv4 由策略规则 `18388`、`18389` 留在 TUN（由核心经代理应答），TUN 不在时止于黑洞（`EINVAL`），发往局域网 resolver 的也不会直连；IPv6 DNS 由路由判为不可达。例外仍是 `10.255.255.254`：它是本机地址，查询走 local 表，不经这两条规则，直接由 WSL DNS 应答（与 2026-11-27 修订相同）。原机器的 resolver 正是它，所以默认 DNS 的接管照样立即消失。
- 绑定了设备的 socket 越过黑洞：查表 `20260` 失败后内核按 on-link 从绑定的网卡发出（不经网关），可以直达 Windows 宿主等同一网段的主机，53 端口的查询也一样。防直连规则在时它们被拒绝。
- 核心若异常退出后由 systemd 重启，`attach` 因找不到本表而拒绝附加路由，黑洞继续生效（不变）。

2026-11-27 修订（原机器 2026-11-28 至 2026-11-29 运行的版本）中的结果：

- DNS 接管立即消失。原机器的 resolver 是 WSL 的本地地址 `10.255.255.254`（位于 `lo`），发往它的查询命中 local 路由表，不经过表 `20260` 和 TUN，于是直接回到 WSL/Windows 的 DNS 路径；已连接的 UDP socket 的下一次查询也是如此。resolver 若是非本地地址，按策略路由仍会进入 TUN，这种情形没有单独测试。
- 其余未绑定设备的 IPv4 在核心存活期间仍按策略路由进入 TUN。显式绑定物理网卡的程序不再被拦截：查表 `20260` 失败后内核按 on-link 直接从物理网卡发出（不经网关），可以直达 Windows 宿主等同一网段的主机。
- 核心随后停止时，TUN 设备和表 `20260` 中的 TUN 默认路由一起消失，未绑定设备的 IPv4 止于常驻黑洞，不经主路由表直连；IPv6 仍被不可达路由阻断。核心若异常退出后由 systemd 重启，`attach` 因找不到本表而拒绝附加路由，黑洞继续生效。

2026-11-15 及更早的版本没有常驻黑洞：同样情况下核心停止后 IPv4 经主路由表直连出站，绑定物理网卡的程序在核心存活期间就可以直连（2026-11-15 在无特权网络命名空间演练中用真实内核确认）。

检测：`xq_proxystatus` 返回 1，显示 `防直连：缺失`、`DNS 接管：无（防直连规则表缺失，DNS 可能正在直连）` 和 `检查异常：防直连规则表缺失`。此时控制器命令失败时附带的提示是 `防直连规则表缺失：DNS 和绑定物理网卡的程序可能正在直连。请执行 sudo xq-proxyctl on 重建，或执行 sudo xq-proxyctl off 恢复原网络。`。没有定时检查，从清空到下一次执行状态命令之间没有任何提示。只清空其中一条链时规则仍失败关闭，`status` 报 `DNS 接管或防直连规则与已安装摘要不匹配`。

恢复：执行 `xq_proxyon`。它按修复式开启处理：第一处改动就是装回并记录只阻断规则（新 DNS 被拒绝，不是直连），然后才做 conntrack、zone、入口端口和单元（能力，2026-11-28 修订起还有 `prepare`、`attach`）的检查；通过后装回完整规则，就地补回路由，核心健康时保持同一进程。检查被拒时停在只阻断形态，`status` 显示“开启尚未完成”。也可以执行 `xq_proxyoff` 回到普通网络。

在真实内核中由 `tests/netns-check.py` 的生命周期各组验证的是：清空规则集或链后，修复式开启先装只阻断规则，检查被拒后新 DNS 被拒绝、物理网卡出口被拒、IPv4 仍进入 TUN；`attach` 拒绝附加路由；TUN 消失后黑洞和规则保留；绑定物理网卡时的 on-link 结果。2026-11-28 修订的 `lan_direct` 和 `ipv6_lan` 组另在删除整张表（`nft delete table inet xq_proxy`）之后验证：发往私网 resolver 的 DNS 留在 TUN 或黑洞，不经物理网卡发出，IPv6 DNS 由路由拒绝。检查通过之后的完整修复（装回完整规则、就地补回路由、保持同一核心进程）只由离线测试的模拟内核覆盖。没有在宿主上清空过规则集。这一节只说明保证到哪里为止，不代表清空规则集是安全操作：ON 期间不要执行 `nft flush ruleset`，也不要启动、重载、重启或停止会清空规则集的 `nftables.service`。

## 已知限制

- 干净 OFF 的预检（`DOH_PROBE`）和核心启动之间仍有间隔：预检通过之后 Karing 才不可用时，ON 照常完成，状态报告默认 DNS 探测失败，防直连规则保留；需要普通网络时执行 OFF。此外，若用户在 Karing 自身的分流规则中把 `1.1.1.1`（`cloudflare-dns.com`）设为直连，则 Karing 的代理节点已死或订阅过期时，这项经 Karing 的 DoH 预检仍会通过，需要保持 Karing 全代理端口对 `1.1.1.1` 走节点转发。
- 整张 `inet xq_proxy` 表被清空（如 `nft flush ruleset`）时，发往 `10.255.255.254` 的 DNS 直达 WSL DNS（2026-11-28 修订中，发往其他地址的 53 端口查询由策略规则留在 TUN 或黑洞），绑定了设备的程序可直达 on-link 主机（Windows 宿主等），未绑定设备的公网 IPv4 进入 TUN 或被黑洞拦下；`status` 与恢复提示会如实报告，但只能在下一次执行命令时发现。见上一节。
- conntrack 是离开 ON 的必要条件：ON 期间不要卸载它；缺少时 OFF 和 `boot-off` 会在改动前拒绝执行。
- conntrack 条目被他人清空（`conntrack -F`）后，核心的连接失去标记，之后的收尾包被拒（失败关闭）；DNS 映射由之后的查询重建。
- OFF 在删除 ON 标记之后失败时，状态显示 `OFF，但存在残留配置`，报错后附带“上一次关闭没有完成…请执行 xq_proxyoff…”的提示；排除原因后再次执行 OFF 会继续清理。本功能的策略规则或路由还在时，ON 会以“上一次 xq_proxyoff 没有完成”拒绝。
- 入口端口只防普通用户：root 或带 `CAP_NET_BIND_SERVICE` 的进程仍可在核心停止的间隙监听 `127.0.0.1:40`，收到这段时间的应用 DNS 查询（它的回答会被丢弃）；之后 `status` 会报告，`attach` 拒绝附加路由，ON 拒绝。
- `ip_unprivileged_port_start` ≤ 40 的系统（例如为 rootless 容器设为 0）不能再从 OFF 开启；已 ON 时只由 `status` 报告。
- 不支持在 ON 状态下直接替换控制器。修订 F 起，从 2026-11-27 及更早的版本这样替换后：旧形态的 `18402` 算别人的规则，ON 被拒绝（`Reserved policy routing priority…`，或已是 ON 时的 `策略路由优先级 18402（-4）已有不属于本功能或被改动的规则…`），要手工删除它（见“路由”）；指向旧入口 1053 的已连接 UDP 映射不再迁移：在 OFF 删除它们或连接跟踪过期之前，这些 socket 的查询发往 `127.0.0.1:1053`（非特权端口，同机任何用户都能监听），不是直连。先 OFF，再用 `upgrade.py`。修订 E 及以前在这种情形下迁移入口、替换旧规则，迁移的几秒内 DNS 失败。
- 发往 systemd-resolved stub `127.0.0.53:53` 的查询同样被接管到代理 DoH，得不到 resolved 的本地合成名称（`_gateway`、主机名返回 NXDOMAIN；`resolvectl query _gateway` 仍返回 `172.21.32.1`）。glibc 用 `hosts: files dns`，主机名由 `/etc/hosts` 解析，实际影响小。
- 同一 WSL 虚拟机中的发行版共享网络命名空间。本发行版在 ON 时停止（例如 `wsl --terminate`）而虚拟机没有重启时，防直连规则、策略路由和表 `20260` 的路由留在内核中，直到本发行版下次启动时由 `boot-off` 清除（按规则推断）：2026-11-28 原机器的重启属于这种情形（`boot_id` 不变、`dummy0` 仍在，重新进入后为干净的 OFF；停止期间的内核状态没有列出；当时没有别的发行版在运行）。这期间其他发行版的网络会受这些规则影响，没有核实；原机器 `/mnt/wsl` 下只有 `resolv.conf`。
- 核心启动时，内核可能在 `attach` 关闭 `xq-tun` 的 IPv6 之前已为它生成一个 IPv6 包（按大小和计数推断是 RS，没有抓包）。2026-11-28 修订由防直连规则第 5 条丢弃、单独计数，没有发出，不是泄漏；`eth0` 自己的 RS、NS 和 MLD 由第 19 条放行，与 OFF 时一样。2026-11-27 修订中这两类包都计入 `output` 链最后一条 reject：原机器核对过的两次核心启动各多计约 1 个，2026-11-28 虚拟机冷启动之后 `eth0` 的 RS 也计入了。见“防直连规则”。
- 被接管的 TCP DNS 由客户端先关闭时，核心（sing-box）要过约 48 秒到 1 分钟以上才关闭自己这一侧：2026-11-28 原机器上 10 个这样的连接约 48 秒后才进入 TIME_WAIT，另一次测试的客户端在 FIN-WAIT-2 等满 60 秒也没有收到核心的 FIN。查询早已得到应答，没有重传，也没有超时中止，无害；只是测量 TCP DNS 的收尾时，查询之后至少等 2 分钟再取计数。
- Windows 网关在 ON 期间变化只在 `status` 中报告，需要再次执行 `xq_proxyon`。
- 冲突检测偏保守：其他 nft 表只要使用 conntrack mark/zone，或本功能核心以外的程序在任意地址占用 TCP/UDP 端口 `40`，ON 都会拒绝。iptables 规则不在检测范围内：包括 iptables-legacy，以及 iptables-nft 兼容层在 `nft -j` 中显示为 `xt` 的 CONNMARK、CT --zone、connmark 等；有这类规则时需自行确认它们不改动 conntrack mark/zone。若这类外来规则把别人的 DNS 流放进 zone `20262`，OFF 和干净 ON 会把这些条目当作本功能的删掉（nft 规则集中能看到的外来 zone/mark 用法仍会拒绝开启）。核心连接标记 `0x04000000` 也没有另做冲突预检（Gemini 第 9 条，部分成立，影响低）：nft 规则集中的外来用法已被拒绝；按 `conntrack --mark` 检查帮助不大，而且每次 OFF 之后都会误报，因为本功能留在 zone 0 的核心连接本来就带这个标记。
- 防直连表摘要按 `nft --stateless list table inet xq_proxy` 的文本计算；nftables 升级或手动修改该表后，状态会报告摘要不匹配，执行 `xq_proxyon` 按修复式开启重新应用即可。
- 首行 `代理状态：已开启（公网经代理；私网直连）`（2026-11-27 修订为 `代理状态：已开启（WSL 全流量）`）在 DNS 探测之前输出；探测失败时以退出码 1 为准。
- 长时间的 ON 期间，`status` 最多等锁 60 秒；新旧控制器的锁路径不同，手动混用时互不排斥。
- 私网直连的后果（2026-11-28 修订，按设计）：ON 时除核心外每个 UID 都能直达 Windows 宿主、局域网和容器的每个端口，不只是 Karing 的 `4066`：Karing 的其他入站端口（记录中还有 `16791`）、Karing 的控制接口（若不只监听回环地址），以及 Windows 上其他代理、VPN 或 DNS 服务。经这些服务出去的流量按那个服务自己的策略走，不经节点 `4066`。建议收紧 Windows 一侧的监听：只把 `4066` 开放给 WSL 的 `vEthernet (WSL)`，其他端口关闭“允许局域网连接”，控制接口绑定 `127.0.0.1`，或在 Windows Defender 防火墙中为 `vEthernet (WSL)` 加入站规则。
- TUN 不接管 Docker（用户 2026-11-28 的决定）：2026-11-28 修订只接管 WSL 根网络命名空间中本机进程发出的流量，转发的流量按主表转发，不经代理、不被过滤。不接管的有：rootful Docker 网桥、macvlan、ipvlan 网络中容器的转发流量；容器发往 `10.255.255.254` 的 DNS（由 WSL 的 DNS 经 Windows DNS 应答）；容器发往局域网或公网 resolver 的 DNS（直连）。照常接管的（都是本机进程）有：rootless 引擎（RootlessKit、slirp4netns、pasta）、Podman 的 aardvark-dns 向上游的查询、`--network host` 的容器、使用 host 网络的 BuildKit，以及 dockerd 自己拉取镜像。路由规则区分不了这些情形。容器需要代理时自己设置，与 VPS 方案相同：dockerd 用 `docker.service.d/http-proxy.conf`，容器用各自的代理环境变量。Gemini 第 4 条（容器 DNS 绕过防直连规则）因此属于按设计；它建议的 input 链没有采纳（见“防直连规则”）。
- 网桥和其他网络命名空间的子网要在 IPv4 私网范围内：本机与容器之间的流量，以及内核替转发的连接发出的 ICMP 错误和 RST，才能直连；子网在范围外时它们进入 TUN。Docker 的默认地址池（`172.17.0.0/16`–`172.31.0.0/16`、`192.168.0.0/16`）都在范围内。`status` 对范围外的 IPv4 子网输出 `提示：`，IPv6 子网不在检查之内。
- 核心 UID（这里是 `999`）在整个虚拟机的网络命名空间中都算核心：以 uid 999 运行的 `--network host` 容器（postgres、redis、mongo 等镜像常用这个 UID），或另一个 WSL 发行版中 UID 为 999 的进程，都被当作核心。这是失败关闭的：它们只能到达 Karing。
- 只接管 53 端口：mDNS、LLMNR、NetBIOS，以及发往局域网或 Windows 一侧 resolver 的 DoT、DoH 都按私网流量直连（见“DNS 接管”）。
- 从源端口 53 连到本机服务的对端（很少见）收不到回包：回包的目的端口是 53，本机发出时按策略规则 `18388`、`18389` 进入 TUN（TUN 不在时止于黑洞），到不了对端；绑定了设备的 socket 的回包从物理网卡发出，被防直连规则第 2 条拒绝（按代码推断，没有测试）。入站包本身的反向路径检查不受影响（见“DNS 接管”）。
- TUN 子网 `172.30.255.0/30`：转发到它的流量进入 TUN，所以其他网络命名空间能到达核心的 TUN，例如发往 `172.30.255.2` 的 DNS 由核心经代理应答。无害，没有为此加规则。TUN 不在时，本机发往这个子网的流量按私网规则（`172.16.0.0/12`）查主表，不进黑洞。
- 失败的 ON 之后，systemd 自动重启的核心不再完成那次 ON（2026-11-28 修订的行为变化，见“ON 与 OFF 的顺序”的“核心启动记录”）：即使它附加了路由，`status` 仍报开启没有完成、返回 1，需要再执行一次 `xq_proxyon`。
- 2026-11-28 修订靠 systemd 的 `ExecStartPreEx`、`ExecStartPostEx` 属性确认 `prepare` 和 `attach` 以特权执行，只在 Ubuntu 24.04 的 systemd 255 上核对过；没有这两个属性的 systemd 上，控制器会报告单元没有以特权执行它们，任何 ON 都被拒绝。
- NSS 和 systemd-resolved（Gemini 第 6 条，部分成立，影响低）：`status` 的 DNS 探测证明的是接管路径，不是 NSS 的解析路径；ON 和 OFF 也不清空任何 DNS 缓存。本机和指南要求的配置不受影响：resolv.conf 由 WSL 生成，`hosts: files dns`，没有 libnss-resolve，也没有 nscd。
- resolver 的识别（Gemini 第 7 条，部分成立，影响低）：修订 F 起控制器不再识别旧版 TUN resolver，只有 `install.py`（也认 `::ffff:` 形式）和 `upgrade.py` 按字符串识别并拒绝它；`172.30.65282`、`0xac1eff02` 这类写法不被识别（修订 E 及以前的控制器可能把它们当成原 DNS 基线），旧版写入器总会写下自己的文件头，WSL 生成的 resolv.conf 也从不这样写。glibc 读到的 IPv4 nameserver 只有 `255.255.255.255` 时也能通过预检：ON 完成，探测得到 `EACCES`，返回 1，防直连规则保留；WSL 同样不会生成这种文件。同一条中“`%scope` 条目让计数出错”不成立：glibc 2.39 保留这些条目（在隔离的命名空间中测试过）。
- OFF 之后只要 zone `20262` 中还剩一条本功能的 DNS 映射，下一次 ON 就按修复的顺序（先保护）执行（Gemini 第 10 条后半，部分成立，影响低）：这是已说明的设计，正常使用中不会出现；在此之前 `status` 会显示 `OFF 状态仍有 1 条本功能 DNS 映射`。
- 升级后到下一次完整启动之前：旧控制器的 OFF 已停止 `xq-proxy-boot.service`（原机器 2026-11-28 02:18:15 即如此，03:18:47 发行版重启时它由启动过程重新运行，离开了这个状态），若此时有人启动 `multi-user.target`（`systemctl isolate multi-user.target`、`systemctl default`），systemd 会再次启动它，新的 `boot-off` 因系统已在运行而拒绝，该单元变为 failed、系统显示 degraded，代理开关不变；但 `isolate`（`systemctl default` 也是 isolate）会同时停止不属于目标的单元，包括没有启用的 `xq-proxy.service`：代理为 ON 时核心随之停止，防直连规则和黑洞保留（失败关闭），`status` 显示 `ON，但配置异常`（含 `代理核心未运行`），需要再次 `xq_proxyon`（拒绝这一步只由离线测试覆盖，单元、核心和系统的状态按 systemd 的行为推断，宿主上没有演练）；2026-11-15 及更早的版本在这种情况下会悄悄关闭代理。
- `check`（修订 E）的 0 和 1 只依据本功能自己的防直连规则（`inet xq_proxy` 表与记录一致）：其他 root 程序在别的表里改写包的标记或路由、换掉 `nft` 本身等不在核实范围内；1 也不说明网络可用，流量或 DNS 可能不通。退出码 2 既可能是规则缺失或被改动，也可能是检查本身没有完成，看 `检查结果：2（…）` 一行区分；被信号杀掉时没有这一行，调用者要按 2 处理。连续多次 4 应当告警。
- 上游探测（修订 E）在 Karing 把 `1.1.1.1` 设为直连时证明不了节点可用（与干净 ON 的预检相同）；它发不带 ALPN 的 HTTP/1.0 `POST`，与核心的请求不完全相同；它要求核心账号到 Karing 的选路是物理网卡和主表，VPN 等别的策略规则先命中时只报 `未探测`；`判断：` 只按失败的阶段给出，WSL 系统时间不准（证书错误）或本机其他防火墙规则拦下核心账号到 Karing 的连接时，同样指向 Karing 或节点，要看上游一行的原始错误。默认 DNS 探测失败时 `status` 最多多用约 18 秒（通常 8 秒以内），期间持有控制锁，`on` 结尾的 `status` 和 `check` 也一样。

不要通过放开非 TUN DNS、全局清空 nftables 或清空全机 conntrack 来解决异常。OFF 清理范围仅为本功能拥有的资源。
