# WSL 全流量代理

本目录对应 WSL 中的 `xq-proxy.service`，作用于当前 WSL 网络命名空间中的全部普通程序。它与另一个 VPS 使用的用户级 `xq-user-proxy`、独立命名空间 `xq-tun` 不同，不能混用服务或控制器。

2026-11-14 20:01 DNS 修复已部署到原 WSL 机器，隔离测试和宿主 DNS、HTTPS、重复开关、核心停止、resolver 重建模拟验收通过，最终保持 ON。当时没有实际新建 WSL 会话或完整重启发行版；此后（截至 2026-11-27）有三次完整发行版启动，每次都由启动复位恢复为 OFF、随后手动 ON 正常，但[从零复现指南](../../../WSL_TUN/WSL-从零复现指南.md)第 9 节要求的 OFF 联网检查和第二终端检查没有记录，那一版没有完成重启验收，详见[部署记录](../../WSL-全流量代理部署记录.md)。本次以已安装的新版 `/usr/local/sbin/xq-proxyctl` 为基线同步归档，保留现场已有的 DNS 恢复校验、完整状态检查和每次 WSL 启动默认 OFF 的行为。

2026-11-15：本目录的 `xq-proxyctl` 与 [WSL_TUN/scripts/xq-proxy](../../../WSL_TUN/scripts/xq-proxy/README.md) 中的副本逐字节相同，当时是待部署的 2026-11-15 修订（SHA256 `73c988924fb669fa28512e2b0153d7e996c5a3708105dbc4311ae8ace282e1f3`），后来没有部署，已被 2026-11-27 修订取代；当时原 WSL 机器安装的是 2026-11-14 版本（`6bf4c30a0fd4e5bb42d519aa7ddf586a09ebd1fe2ed65eec55d8b6a136880708`，2026-11-28 已换成 2026-11-27 修订）。修订有两处：从干净的 OFF 开启时，先完成只读检查、resolver 预检、Karing 握手和核心配置校验，失败不改动网络，已是 ON 或有残留时仍先装防直连规则；只有迁移旧版 TUN resolver 时才依赖原 DNS 备份。防直连和 DNS 接管规则没有变化，`tests/netns-check.py` 不变。这一版本通过了离线测试、无特权网络命名空间中的演练和 root 下的 `tests/netns-check.py`（2026-11-15，5 组 PASS），没有在宿主上执行过 ON/OFF。

2026-11-27：本目录的 `xq-proxyctl`、两个 unit、`proxy.bash` 和 `tests/netns-check.py` 与 WSL_TUN 中的副本逐字节相同，现在是 **2026-11-27 修订**：`xq-proxyctl` SHA256 `13d565953691edf55f28845e2d86b415f7b9db5cfc37bc9631aa9bfadeb6be5e`，`xq-proxy.service` `bb58a34dfd8f4df94b5624baf4b4ef5ace20f92ff71964f5de992a404a3b97e0`（新增 `CAP_NET_BIND_SERVICE`），`xq-proxy-boot.service` 和 `proxy.bash` 不变，`tests/netns-check.py` 的校验值见 [WSL_TUN/SHA256SUMS](../../../WSL_TUN/SHA256SUMS)。它保留 2026-11-15 的两处变化，另把 DNS 入口改为普通用户不能绑定的特权端口 `127.0.0.1:40`，在路由表 `20260` 常驻 IPv4 黑洞路由，修复式开启先装回只阻断规则，核心连接的收尾包按连接标记放行，`status` 的退出码和提示更明确。修订通过了离线测试、无特权和 root 下的隔离命名空间测试以及四轮独立审查，部署前没有在任何宿主上执行过 ON/OFF；2026-11-28 部署到原 WSL 机器并通过验收，见下一段。两版差异和部署、验收、回滚步骤见[部署记录](../../WSL-全流量代理部署记录.md)的“2026-11-27 修订（2026-11-28 部署到本机）”（部署记录中的“本机”是原 WSL 机器）；ON/OFF 的完整顺序、机制细节和已知限制见 [WSL_TUN 的脚本说明](../../../WSL_TUN/scripts/xq-proxy/README.md)。

2026-11-28：原 WSL 机器用 WSL_TUN 的 `upgrade.py` 从 2026-11-14 版本升级到本目录的 2026-11-27 修订（02:18:37 `--install`，替换了控制器和 `xq-proxy.service`，旧文件备份在 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252`）；已安装的控制器、两个 unit 和 `proxy.bash` 与本目录副本逐字节相同。`upgrade.py` 列出的验收第 1–5 步和指南第 9 节的检查都已通过：02:18:44 第一次 ON 和状态检查正常；03:17–03:23 重复 ON 没有重启核心，OFF 后状态干净，ON 状态下 `wsl --terminate` 发行版之后 `boot-off` 在启动过程中复位为 OFF、OFF 时联网正常，OFF 不再停止 `xq-proxy-boot.service`。这次 WSL 虚拟机没有随发行版重启（`boot_id` 不变、`dummy0` 仍在），按此推断 `boot-off` 清除的是 ON 留在内核中的规则和路由；新控制器还没有经历过虚拟机冷启动。第二终端检查不是用户做的，由 Claude 在新的交互式 bash 中复现。部署后约 15 分钟的计数中，2026-11-27 查明的核心连接收尾包和被改写 TCP DNS 的收尾包都不再被拒；核心启动时（02:18:43、03:20:14 两次都是如此），内核在 `attach` 关闭 `xq-tun` 的 IPv6 之前为它生成的 1 个 IPv6 包（按大小为路由器请求）被最后一条 reject 拒绝，没有发出，不是泄漏，所以本目录 `xq-proxyctl` 中 `attach_routes()` 的注释 “IPv6 never starts on it” 和 `disable_tun_ipv6()` 文档字符串中的同类说法都不准确，留到下一次修订改正。经过、计数和仍未在宿主上观察到的项目见部署记录的“2026-11-28 部署与验收”；这一条和核心晚约 48 秒到 1 分钟以上才关闭被接管的 TCP DNS 连接（无害）也列在 WSL_TUN 脚本说明的“已知限制”中。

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

2026-11-27 修订的 `status` 只在 ON 且完整健康、或 OFF 且干净时返回 0；故障、残留、开启尚未完成和 DNS zone 中不属于本功能的连接都返回 1。普通用户不加 sudo 运行控制器时，它只打印一行需要 root 的提示并返回 1（2026-11-14 版本会打印 `PermissionError` 回溯）。

## DNS 修复

旧实现开启代理时把 `/etc/resolv.conf` 写成 TUN DNS，但 WSL 新建会话可能将其重新链接到 WSL DNS。后者走 loopback，命中防直连规则，于是核心仍运行、网站却无法解析。

修复版保留 WSL 自动 DNS 和原 resolver 链接，控制器不再在每次 attach 时改写该文件。ON 时，自有 nftables 规则将应用 IPv4 TCP/UDP 53 查询转交本地 DNS 入口，sing-box 通过既有 Karing SOCKS5 上游发起 DoH 查询。2026-11-14 版本的入口为 `127.0.0.1:1053`；本目录的 2026-11-27 修订（原 WSL 机器 2026-11-28 起运行）改为特权端口 `127.0.0.1:40`，普通用户不能绑定，核心靠 `CAP_NET_BIND_SERVICE` 绑定，不属于核心的入口回包被丢弃。普通 IPv4 TCP/UDP 仍走 TUN；IPv6 保持明确阻断。

DNS 使用专用 conntrack zone `20262` 和标记位 `0x02000000`（2026-11-27 修订另用 `0x04000000` 标记核心发起的连接）。OFF 先停止新建 DNS 改写、保留 guard，再停止核心并精确清理本功能的 DNS 映射，最后移除自有路由和 guard，恢复 Windows DNS；2026-11-27 修订只删本功能自己的规则和路由，删完重新列出核对，并清理 zone 中本功能留下的其他连接。专用核心 UID 仅不参与应用 DNS 改写，没有任意公网直连权限。

依赖：Python 3、systemd、iproute2、nftables、`conntrack`、util-linux（`runuser`、`unshare`）、sing-box `1.14.4`；2026-11-27 修订还要求 `net.ipv4.ip_unprivileged_port_start` 大于 40（内核默认 1024）。2026-11-14 已在原 WSL 机器安装 conntrack 及其库依赖。这是配套文件归档，不是独立的一键安装器；复制到其他 WSL 前需核对账号、端口占用、网关、保留路由与 conntrack 资源冲突。

## 检查

状态检查会区分配置完整性与有时间限制的系统默认 DNS 探测，不再仅凭 resolver 是否为链接来判定正常与否。

```bash
sudo /usr/local/sbin/xq-proxyctl status
sudo journalctl -u xq-proxy.service -u xq-proxy-boot.service -n 80 --no-pager
sudo journalctl -t xq-proxyctl -n 80 --no-pager
sudo nft list table inet xq_proxy
```

`xq-proxyctl` 标签包含启停结果、默认 DNS 探测失败及控制器异常，核心连接日志仍在服务 journal 中。2026-11-27 修订的 ON、OFF 和 `boot-off` 完成事件末尾带 `controller <控制器 sha256 的前 12 位>`（本修订为 `controller 13d565953691`），用来区分新旧版本写下的记录。

隔离规则测试只允许在新建的临时网络命名空间运行，不能用它替代宿主 ON/OFF 与新会话验收。在本目录运行；它载入本目录的 `xq-proxyctl`，开头打印所测控制器和测试自身的 sha256。首次运行可能在宿主留下一个未启用、无地址的 `dummy0`（WSL 虚拟机重启后消失；`wsl --terminate` 不一定重启虚拟机），原本没有时可用 `sudo ip link del dummy0` 删除（这会改动宿主的网络接口，须由用户在自己的终端执行）：

```bash
unshare --user --map-root-user --net python3 -I -B tests/netns-check.py    # 无 root：跳过 5 个需要多个真实 UID 的组
sudo unshare --net python3 -I -B tests/netns-check.py                      # root：全部组
```

2026-11-27/28 对 WSL_TUN 中逐字节相同的副本：无 root 形态 22 组 PASS（连跑 3 次），root 形态 27 组 PASS（连跑 2 次）；本目录的副本没有单独再运行。

不要通过放开非 TUN DNS、全局清空 nftables 或清空全机 conntrack 来解决异常。OFF 清理范围仅为本功能拥有的资源。清空整个 nftables 规则集（`nft flush ruleset`，或启动、重载、重启、停止会清空规则集的 `nftables.service`）会同时删除防直连和 DNS 接管：状态命令返回 1 并报告 `检查异常：防直连规则表缺失`，执行 `xq_proxyon` 会先装回防直连规则。2026-11-27 修订先装回只阻断形态的规则，再做可能拒绝的检查；它的常驻黑洞让核心停止后未绑定设备的 IPv4 不再直连，但发往 `10.255.255.254` 的 DNS 和绑定物理网卡的程序仍可直达，见 WSL_TUN 脚本说明的“nftables 规则集被整体清空”和“已知限制”。
