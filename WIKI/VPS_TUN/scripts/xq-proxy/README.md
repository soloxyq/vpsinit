# WSL 全流量代理

本目录对应 WSL 中的 `xq-proxy.service`，作用于当前 WSL 网络命名空间中的全部普通程序。它与另一个 VPS 使用的用户级 `xq-user-proxy`、独立命名空间 `xq-tun` 不同，不能混用服务或控制器。

2026-11-14 20:01 DNS 修复已部署到原 WSL 机器，隔离测试和宿主 DNS、HTTPS、重复开关、核心停止、resolver 重建模拟验收通过，最终保持 ON。当时没有实际新建 WSL 会话或完整重启发行版；此后（截至 2026-11-27）有三次完整发行版启动，每次都由启动复位恢复为 OFF、随后手动 ON 正常，但[从零复现指南](../../../WSL_TUN/WSL-从零复现指南.md)第 9 节要求的 OFF 联网检查和第二终端检查没有记录，那一版没有完成重启验收，详见[部署记录](../../WSL-全流量代理部署记录.md)。本次以已安装的新版 `/usr/local/sbin/xq-proxyctl` 为基线同步归档，保留现场已有的 DNS 恢复校验、完整状态检查和每次 WSL 启动默认 OFF 的行为。

2026-11-15：本目录的 `xq-proxyctl` 与 [WSL_TUN/scripts/xq-proxy](../../../WSL_TUN/scripts/xq-proxy/README.md) 中的副本逐字节相同，当时是待部署的 2026-11-15 修订（SHA256 `73c988924fb669fa28512e2b0153d7e996c5a3708105dbc4311ae8ace282e1f3`），后来没有部署，已被 2026-11-27 修订取代；当时原 WSL 机器安装的是 2026-11-14 版本（`6bf4c30a0fd4e5bb42d519aa7ddf586a09ebd1fe2ed65eec55d8b6a136880708`，2026-11-28 已换成 2026-11-27 修订）。修订有两处：从干净的 OFF 开启时，先完成只读检查、resolver 预检、Karing 握手和核心配置校验，失败不改动网络，已是 ON 或有残留时仍先装防直连规则；只有迁移旧版 TUN resolver 时才依赖原 DNS 备份。防直连和 DNS 接管规则没有变化，`tests/netns-check.py` 不变。这一版本通过了离线测试、无特权网络命名空间中的演练和 root 下的 `tests/netns-check.py`（2026-11-15，5 组 PASS），没有在宿主上执行过 ON/OFF。

2026-11-27：本目录的 `xq-proxyctl`、两个 unit、`proxy.bash` 和 `tests/netns-check.py` 与 WSL_TUN 中的副本逐字节相同，当时是 **2026-11-27 修订**：`xq-proxyctl` SHA256 `13d565953691edf55f28845e2d86b415f7b9db5cfc37bc9631aa9bfadeb6be5e`，`xq-proxy.service` `bb58a34dfd8f4df94b5624baf4b4ef5ace20f92ff71964f5de992a404a3b97e0`（新增 `CAP_NET_BIND_SERVICE`），`xq-proxy-boot.service` 和 `proxy.bash` 不变，`tests/netns-check.py` 的校验值见 [WSL_TUN/SHA256SUMS](../../../WSL_TUN/SHA256SUMS)。它保留 2026-11-15 的两处变化，另把 DNS 入口改为普通用户不能绑定的特权端口 `127.0.0.1:40`，在路由表 `20260` 常驻 IPv4 黑洞路由，修复式开启先装回只阻断规则，核心连接的收尾包按连接标记放行，`status` 的退出码和提示更明确。修订通过了离线测试、无特权和 root 下的隔离命名空间测试以及四轮独立审查，部署前没有在任何宿主上执行过 ON/OFF；2026-11-28 部署到原 WSL 机器并通过验收，见下一段。两版差异和部署、验收、回滚步骤见[部署记录](../../WSL-全流量代理部署记录.md)的“2026-11-27 修订（2026-11-28 部署到本机）”（部署记录中的“本机”是原 WSL 机器）；ON/OFF 的完整顺序、机制细节和已知限制见 [WSL_TUN 的脚本说明](../../../WSL_TUN/scripts/xq-proxy/README.md)。

2026-11-28：原 WSL 机器用 WSL_TUN 的 `upgrade.py` 从 2026-11-14 版本升级到当时本目录的 2026-11-27 修订（02:18:37 `--install`，替换了控制器和 `xq-proxy.service`，旧文件备份在 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252`）；已安装的控制器、两个 unit 和 `proxy.bash` 与当时本目录的副本逐字节相同。`upgrade.py` 列出的验收第 1–5 步和指南第 9 节的检查都已通过：02:18:44 第一次 ON 和状态检查正常；03:17–03:23 重复 ON 没有重启核心，OFF 后状态干净，ON 状态下 `wsl --terminate` 发行版之后 `boot-off` 在启动过程中复位为 OFF、OFF 时联网正常，OFF 不再停止 `xq-proxy-boot.service`。这次 WSL 虚拟机没有随发行版重启（`boot_id` 不变、`dummy0` 仍在），按此推断 `boot-off` 清除的是 ON 留在内核中的规则和路由；新控制器还没有经历过虚拟机冷启动。第二终端检查不是用户做的，由 Claude 在新的交互式 bash 中复现。部署后约 15 分钟的计数中，2026-11-27 查明的核心连接收尾包和被改写 TCP DNS 的收尾包都不再被拒；核心启动时（02:18:43、03:20:14 两次都是如此），内核在 `attach` 关闭 `xq-tun` 的 IPv6 之前为它生成的 1 个 IPv6 包（按大小为路由器请求）被最后一条 reject 拒绝，没有发出，不是泄漏，所以当时本目录 `xq-proxyctl` 中 `attach_routes()` 的注释 “IPv6 never starts on it” 和 `disable_tun_ipv6()` 文档字符串中的同类说法都不准确，留到下一次修订改正（2026-11-28 修订已改正）。经过、计数和仍未在宿主上观察到的项目见部署记录的“2026-11-28 部署与验收”；这一条和核心晚约 48 秒到 1 分钟以上才关闭被接管的 TCP DNS 连接（无害）也列在 WSL_TUN 脚本说明的“已知限制”中。当天 16:26:32 和 16:27:09 虚拟机两次冷启动，两次 `boot-off` 都由 2026-11-27 控制器正常复位为 OFF（第一次冷启动时 ON 标记仍在）。

2026-11-28 修订：本目录的 `xq-proxyctl`、两个 unit、`proxy.bash` 和 `tests/netns-check.py` 当时与 WSL_TUN 中的副本逐字节相同，是 **2026-11-28 修订**：`xq-proxyctl` SHA256 `a744affb0ad67a346c80622f0a85a247aa9a4a2e4d9ee7ea0a7a86321781ab78`，`xq-proxy.service` `0014f835a33806e2086581796cff53fc835c17add212ed8b4505cfdc7c3f29c6`（新增 `ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare`），`proxy.bash` `b581cc3edfdeb8c2ddc31e427929aab6f0375aef9f37061b99e5baba423a2d9c`（2026-11-14 以来第一次改动），`xq-proxy-boot.service` 不变。它已在仓库中实现并通过测试，2026-11-29 由用户在自己的终端、从干净的 OFF 用 WSL_TUN 的 `upgrade.py` 部署到原 WSL 机器，见下一段。主要改动：只接管 WSL 根网络命名空间中本机进程发出的流量（新策略规则都带 `iif lo`，防直连规则去掉 `forward` 链，Docker 等转发的流量不经代理，容器自己设置代理）；ON 时私网地址从 `eth0` 直连，范围与 VPS 方案相同，Windows 经 WSL IP 访问 WSL 内的服务也能收到回包；DNS 仍全部接管，另加策略规则 `18388`、`18389`；源路由在私网放行之前拒绝；`prepare` 和 `attach` 按核心启动记录配合，systemd 自动重启的核心不再完成失败的 ON；控制器在宿主网络命名空间以外拒绝执行；`xq_proxyoff` 在 OFF 成功后返回 0。细节、测试结果和部署步骤见 [WSL_TUN 的脚本说明](../../../WSL_TUN/scripts/xq-proxy/README.md)。

2026-11-29：原 WSL 机器用 WSL_TUN 的 `upgrade.py` 从 2026-11-27 修订升级到 2026-11-28 修订（00:33:05 `--install`，替换了控制器、`xq-proxy.service` 和 `proxy.bash`，旧文件备份在 `/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9`）。00:33:17 第一次 ON 健康，00:33–00:46 完成验收：私网直连、从 Windows 经 WSL IP 访问 WSL 内的服务、重复 ON 不重启核心、新函数的 OFF 返回 0 且状态干净；ON 状态下重启时虚拟机冷启动，`boot-off` 由 2026-11-28 控制器复位为 OFF（`controller a744affb0ad6`）。`xq-tun` 的 RS 由第 5 条丢弃，冷启动之后 `eth0` 的 RS 由第 19 条放行，最后一条 reject 为 0。重启之后没有做指南第 9 节的 OFF 联网检查和第二终端检查。经过和只由测试覆盖的项目见[部署记录](../../WSL-全流量代理部署记录.md)的“2026-11-29 部署与验收”。

2026-12-04 修订（修订 A）：本目录的 `xq-proxyctl`、两个 unit、`proxy.bash` 和 `tests/netns-check.py` 当时同步到 **2026-12-04 修订 A**：`xq-proxyctl` SHA256 `6b45c3c2b2e197204f036e877d95eeda73bff03b51b4c0b38b5481a201bbc4be`，`xq-proxy.service` `a8eeb9fecf9561930aa1fadbad0abfcd9454ffa2dd1a0af7a7ff05684ce586eb`（`Restart=always` 加指数退避 `2s→60s`），`proxy.bash` `d20218c94525aa320e822678f245ca1b3263cbcaff07caff9b8c870e3a191305`（`xq_proxyon` 返回码以控制器为准、优先 `icanhazip.com`、补清 `ftp_proxy`），`xq-proxy-boot.service` 不变。主要改动：核心配置拒绝公网 ICMP 消除假 ping 通、干净 ON 前经 Karing 全链路 `DOH_PROBE` 预检、`status` 增加内核实际选路与部署文件检查及 `--local`/`--fingerprint`、区分“没有”与“无法核实”、`prepare` 校验配置内容、`state.json` 损坏改名留存清理，以及新增只读验收脚本 `tests/host-accept.py`。2026-12-04 已在 `workpcchris` 完成离线/隔离测试、原地升级、回滚演练、再升级、`host-accept.py`（OFF 12 PASS / ON 21 PASS）与 ON 状态 `wsl --shutdown` 冷启动 `boot-off` 复位（`controller 6b45c3c2b2e1`）。

2026-12-05 修订（修订 B）：本目录的 `xq-proxyctl`、两个 unit、`proxy.bash` 和 `tests/netns-check.py` 当时同步到 **2026-12-05 修订 B**：`xq-proxyctl` SHA256 `a77a5d894e086bff364f2dbdecb58ebec5a6fded1f677ef194e0f70be7b1d882`，`proxy.bash` `1a42807ada7fdd57cc6417cec032ef1c4a746ada072efbb6d3e1203b263558c0`（`xq_proxystatus` 支持 `--local`、`--quick`、`--fingerprint`），`xq-proxy.service` 和 `xq-proxy-boot.service` 不变。主要改动：损坏 `state.json` 的恢复凭据在 `set_aside_state()` 时原子落盘（跨中断重试 OFF 不丢 zone `20262` 归属）、`core_unit_state()` 改用 `systemctl show` 校验 `ActiveState`/`SubState` 杜绝查询出错误判干净 OFF、`status` 与 `host-accept.py` 独立检查 `xq-proxy-boot.service` 启用状态、普通用户免密码执行 `fingerprint` 与 `status --quick`，以及 `upgrade.py --list` 只读备份盘点。修订 B 于 2026-12-05 部署到 `workpcchris`（从修订 A 原地升级），OFF 13 条、ON 22 条 PASS，2026-12-09 被修订 C 替换。详见 [WSL_TUN 的脚本说明](../../../WSL_TUN/scripts/xq-proxy/README.md) 与 [部署记录](../../WSL-全流量代理部署记录.md)。

新 WSL 的安装入口在 [WSL_TUN/scripts/xq-proxy](../../../WSL_TUN/scripts/xq-proxy/README.md)：那里的首次安装器 `install.py` 按 [WSL 从零复现指南](../../../WSL_TUN/WSL-从零复现指南.md) 安装同一版本控制器、两个 unit 和 `proxy.bash`。已经装过本方案的机器不要再次运行首次安装器，改用那里的 `upgrade.py` 原地升级（指南第 12 节）。本目录只保留相同的控制器、unit、`proxy.bash` 与隔离测试，供 VPS_TUN 文档引用，没有 `install.py`、`upgrade.py` 和离线测试，不单独作为安装或升级入口。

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

完整关闭必须使用 `off`。单独停止核心会留下防直连规则（2026-11-27 修订还有常驻黑洞路由），普通程序不会自动恢复公网直连。`xq-proxy-boot.service` 使用 `boot-off`，每次发行版启动都先恢复 OFF；它不再自动开启上次的 ON 状态。2026-11-27 修订的 `boot-off` 只在系统启动过程中复位，系统已在运行时再次启动这个单元会被拒绝，开关保持不变。

2026-11-27 修订的 `status` 只在 ON 且完整健康、或 OFF 且干净时返回 0；故障、残留、开启尚未完成和 DNS zone 中不属于本功能的连接都返回 1。普通用户不加 sudo 运行控制器时，它只打印一行需要 root 的提示并返回 1（2026-11-14 版本会打印 `PermissionError` 回溯）。2026-11-28 修订的 ON 状态首行为 `代理状态：已开启（公网经代理；私网直连）`；在宿主网络命名空间以外运行时只打印一行拒绝，journal 记 WARNING `controller refused: …`，返回 1；`xq_proxyoff` 在 OFF 成功后返回 0，`xq_proxystatus` 带参数时返回 2。

## DNS 修复

旧实现开启代理时把 `/etc/resolv.conf` 写成 TUN DNS，但 WSL 新建会话可能将其重新链接到 WSL DNS。后者走 loopback，命中防直连规则，于是核心仍运行、网站却无法解析。

修复版保留 WSL 自动 DNS 和原 resolver 链接，控制器不再在每次 attach 时改写该文件。ON 时，自有 nftables 规则将应用 IPv4 TCP/UDP 53 查询转交本地 DNS 入口，sing-box 通过既有 Karing SOCKS5 上游发起 DoH 查询。2026-11-14 版本的入口为 `127.0.0.1:1053`；2026-11-27 修订（原 WSL 机器 2026-11-28 至 2026-11-29 运行）起改为特权端口 `127.0.0.1:40`（本目录的 2026-11-28 修订不变），普通用户不能绑定，核心靠 `CAP_NET_BIND_SERVICE` 绑定，不属于核心的入口回包被丢弃。2026-11-27 修订中普通 IPv4 TCP/UDP 都走 TUN，IPv6 保持明确阻断；2026-11-28 修订中只有发往公网的 IPv4 走 TUN，私网地址（IPv4 和 IPv6）从 `eth0` 直连，其余 IPv6 保持阻断，IPv6 DNS 被拒绝。

DNS 使用专用 conntrack zone `20262` 和标记位 `0x02000000`（2026-11-27 修订另用 `0x04000000` 标记核心发起的连接）。OFF 先停止新建 DNS 改写、保留 guard，再停止核心并精确清理本功能的 DNS 映射，最后移除自有路由和 guard，恢复 Windows DNS；2026-11-27 修订只删本功能自己的规则和路由，删完重新列出核对，并清理 zone 中本功能留下的其他连接。专用核心 UID 仅不参与应用 DNS 改写，没有任意公网直连权限（2026-11-28 修订中它的 socket 只能到达 Karing，私网地址也不例外）。

依赖：Python 3、systemd、iproute2、nftables、`conntrack`、util-linux（`runuser`、`unshare`）、sing-box `1.14.4`；2026-11-27 修订还要求 `net.ipv4.ip_unprivileged_port_start` 大于 40（内核默认 1024）；2026-11-28 修订还要用 systemd 的 `ExecStartPreEx`、`ExecStartPostEx` 属性确认 `prepare`、`attach` 以特权执行（只在 Ubuntu 24.04 的 systemd 255 上核对过）。2026-11-14 已在原 WSL 机器安装 conntrack 及其库依赖。这是配套文件归档，不是独立的一键安装器；复制到其他 WSL 前需核对账号、端口占用、网关、保留路由与 conntrack 资源冲突。

## 检查

状态检查会区分配置完整性与有时间限制的系统默认 DNS 探测，不再仅凭 resolver 是否为链接来判定正常与否。

```bash
sudo /usr/local/sbin/xq-proxyctl status
sudo journalctl -u xq-proxy.service -u xq-proxy-boot.service -n 80 --no-pager
sudo journalctl -t xq-proxyctl -n 80 --no-pager
sudo nft list table inet xq_proxy
```

`xq-proxyctl` 标签包含启停结果、默认 DNS 探测失败及控制器异常，核心连接日志仍在服务 journal 中。2026-11-27 修订起的 ON、OFF 和 `boot-off` 完成事件末尾带 `controller <控制器 sha256 的前 12 位>`（2026-11-27 修订为 `controller 13d565953691`，2026-11-28 修订为 `controller a744affb0ad6`，2026-12-04 修订 A 为 `controller 6b45c3c2b2e1`，2026-12-05 修订 B 为 `controller a77a5d894e08`，2026-12-09 修订 C 为 `controller 072373a8e6c1`，修订 D 为 `controller 51cacb56db50`），用来区分新旧版本写下的记录。

隔离规则测试只允许在新建的临时网络命名空间运行，不能用它替代宿主 ON/OFF 与新会话验收。在本目录运行；它载入本目录的 `xq-proxyctl`，开头打印所测控制器和测试自身的 sha256。2026-11-27 修订的测试首次运行可能在宿主留下一个未启用、无地址的 `dummy0`（WSL 虚拟机重启后消失；`wsl --terminate` 不一定重启虚拟机），原本没有时可用 `sudo ip link del dummy0` 删除（这会改动宿主的网络接口，须由用户在自己的终端执行）；原 WSL 机器上的 `dummy0` 已随 2026-11-29 00:44 的虚拟机重启消失。2026-11-28 修订的测试只建 veth、网桥和 TUN，三者的驱动没有内建或加载时拒绝运行，不再因建接口自动加载模块：

```bash
unshare --user --map-root-user --net python3 -I -B tests/netns-check.py    # 无 root：跳过需要两个真实 UID 的 exercise 组
sudo unshare --net python3 -I -B tests/netns-check.py                      # root：全部组
```

2026-11-27/28 对 WSL_TUN 中逐字节相同的 2026-11-27 修订副本：无 root 形态 22 组 PASS（连跑 3 次），root 形态 27 组 PASS（连跑 2 次）。2026-11-28 对 2026-11-28 修订副本：无 root 形态 36 条 PASS、1 条 SKIPPED，root 形态 41 条 PASS、0 条 SKIPPED。2026-12-04 对 2026-12-04 修订 A 副本：无 root 形态 39 条 PASS、1 条 SKIPPED，root 形态 44 条 PASS、0 条 SKIPPED，退出码都为 0。修订 B、C 的结果相同（修订 C 的 root 形态 2026-12-09 由用户运行）。2026-12-09 对修订 D 副本：无 root 形态 39 条 PASS、1 条 SKIPPED，root 形态 47 条 PASS（新增应用 UID 的 LSRR、SSRR 和邻居条目三条）。2026-12-10 对修订 E 副本：无 root 形态 40 条 PASS、1 条 SKIPPED，root 形态 48 条 PASS（新增 `check()` 对真实内核规则的判定一条）。2026-12-10 对修订 F 副本：无 root 形态 39 条 PASS、1 条 SKIPPED，root 形态 47 条 PASS（删去入口迁移一条）。本目录的副本都没有单独再运行。

不要通过放开非 TUN DNS、全局清空 nftables 或清空全机 conntrack 来解决异常。OFF 清理范围仅为本功能拥有的资源。清空整个 nftables 规则集（`nft flush ruleset`，或启动、重载、重启、停止会清空规则集的 `nftables.service`）会同时删除防直连和 DNS 接管：状态命令返回 1 并报告 `检查异常：防直连规则表缺失`，执行 `xq_proxyon` 会先装回防直连规则。2026-11-27 修订先装回只阻断形态的规则，再做可能拒绝的检查；它的常驻黑洞让核心停止后未绑定设备的 IPv4 不再直连，但发往 `10.255.255.254` 的 DNS 和绑定物理网卡的程序仍可直达。2026-11-28 修订中私网地址本来就直连，53 端口查询（发往私网地址的也一样）由策略规则 `18388`、`18389` 留在 TUN 或黑洞，发往 `10.255.255.254` 的 DNS 和绑定了设备的程序仍与上面相同。见 WSL_TUN 脚本说明的“nftables 规则集被整体清空”和“已知限制”。

2026-12-09 修订（修订 C）：本目录的 `xq-proxyctl`、两个 unit、`proxy.bash` 和 `tests/netns-check.py` 当时与 WSL_TUN 中的副本逐字节相同，是 **2026-12-09 修订 C**：`xq-proxyctl` SHA256 `072373a8e6c1f20ae80e5548fd6d4fce1e8603924bad48922b442a1075e6cf9a`，其余文件与修订 B 相同。控制器只改了一处行为：损坏 `state.json` 改名留存后的 OFF 先停止 DNS 改写再删映射（并补完改名与写入恢复记录之间被中断的情形）。同一修订的 `upgrade.py` 失败记录收尾和 `host-accept.py` 判定改动不在本目录。修订 C 于 2026-12-09 部署到 `workpcchris` 并通过验收，详见 [WSL_TUN 的脚本说明](../../../WSL_TUN/scripts/xq-proxy/README.md#2026-12-09-修订-c) 与 [部署记录](../../WSL-全流量代理部署记录.md)。

2026-12-09 修订 D：本目录的 `xq-proxyctl`、两个 unit、`proxy.bash` 和 `tests/netns-check.py` 当时与 WSL_TUN 中的副本逐字节相同，是 **2026-12-09 修订 D**：`xq-proxyctl` SHA256 `51cacb56db500d114e9b97d72b052b5972b6aab75be17d5c1d58de864e0d5712`，`xq-proxy.service` `db2771ef112ad6a1b4f54ca3ef74dc13cc2bd0fdf14edba84823f9592ff19bab`（核心从标准输入读配置，`SIGHUP` 不再让它重建 TUN），`proxy.bash` 和 `xq-proxy-boot.service` 与修订 C 相同。控制器的改动：DoH 预检改发 `POST`；配置中重复的键算偏离；OFF 状态分清“存在残留”和“无法核实”、报告挡住开启的 `xq-tun`，`--quick` 不把别人的路由算作残留。`tests/netns-check.py` 按 `(st_dev, st_ino)` 比较命名空间，并加了应用 UID 的 LSRR、SSRR 和邻居条目的检查。修订 D 通过了离线、命名空间、变异测试与独立代理审查，并于 2026-12-09 19:06 部署到 `workpcchris`，通过 OFF/ON、`SIGHUP` 与冷启动 `boot-off` 验收；详见 [WSL_TUN 的脚本说明](../../../WSL_TUN/scripts/xq-proxy/README.md#2026-12-09-修订-d) 与 [部署记录](../../WSL-全流量代理部署记录.md)。

2026-12-10 修订 E：本目录的 `xq-proxyctl`、两个 unit、`proxy.bash` 和 `tests/netns-check.py` 当时与 WSL_TUN 中的副本逐字节相同，是 **2026-12-10 修订 E**：`xq-proxyctl` SHA256 `b326a0d8d087cba04af7036d57c6803bf348769b5a6889ce0c610928c29d968f`，其余文件与修订 D 相同。控制器新增 `check` 命令（退出码 0 健康、1 有问题但防直连规则已核实、2 无法确认没有直连、3 OFF、4 控制锁被占用而跳过），默认 DNS 探测失败时以核心账号绕过核心、经 Karing 探测上游并复测（`status --upstream` 单独探测），OFF 状态只在核心确定已停止时报告同名 `xq-tun`；`tests/netns-check.py` 新增 `check()` 对真实内核规则的判定一组。修订 E 通过了离线、命名空间、变异测试与独立代理审查，没有单独部署（改动都在修订 F 中）；详见 [WSL_TUN 的脚本说明](../../../WSL_TUN/scripts/xq-proxy/README.md#2026-12-10-修订-e)。

历史记录：2026-12-10 修订 F：本目录的 `xq-proxyctl`、两个 unit、`proxy.bash` 和 `tests/netns-check.py` 当时与 WSL_TUN 中的副本逐字节相同，是 **2026-12-10 修订 F**：`xq-proxyctl` SHA256 `2286fa54b7c1151040aa4abb5abd48150db2792ab3b18e9fc9b179a4d71fa66d`，其余文件与修订 D 相同。它在修订 E 之上删掉 2026-11-28 之前的迁移代码（旧版 TUN resolver `172.30.255.2` 的恢复、DNS 入口 1053 → 40 的迁移、旧形态 `18402` 的替换）；上文所说的入口迁移和旧 resolver 恢复只对当时的控制器成立。修订 F 于 2026-12-10 15:47 用 WSL_TUN 的 `upgrade.py` 部署到 `workpcchris` 并通过验收，2026-12-11 07:16 原 WSL 机器也从 2026-11-28 修订直接升级到它并通过验收；详见 [WSL_TUN 的脚本说明](../../../WSL_TUN/scripts/xq-proxy/README.md#2026-12-10-修订-f)。

2026-12-11 修订 G：当前副本同步 WSL_TUN 修订 G 的控制器（SHA256 `704305c42dcc35f472382e48a1581ebf8c4a578fd12e1f1722e30e4d187fd4f7`），加入 state.json 字段类型校验；部署与升级仍以 WSL_TUN 目录为准。
