# 在另一台 WSL 从零复现

本页是新环境的执行入口，按顺序操作。历史审查和操作记录用于排错，不应按时间顺序全部重新执行。已经运行本方案的机器（例如原机器）不要按本页重新安装，也不要再运行 `install.py`，改按第 12 节用 `upgrade.py` 升级。

本流程对应已经验证的 **Windows 11 + WSL2 + Ubuntu 24.04 + amd64 + NAT 网络 + systemd**，以及 sing-box **1.14.4**、Ubuntu 软件源的 conntrack **1.4.8**。其他发行版、ARM64 或 mirrored 网络需要另外适配；不能直接假定这份控制器适用。

目标行为：美式英语、洛杉矶时区；完整启动 Ubuntu/WSL 默认 OFF；手动 ON 后启用 TUN、代理 DNS 和防直连：WSL 自己发往公网的流量经 TUN 走代理，私网地址（局域网、Windows 宿主、容器网段）直连，Docker 等其他网络命名空间不被接管（容器自己设置代理），应用 DNS 在网络层接管，不改写 `/etc/resolv.conf`；同一环境中新开终端不改变状态；没有健康定时器。普通 OFF 网络可以联网，但具体网站是否可达由原网络决定。

第 3、8、9、10、12 节中的 `xq_proxyon`、`xq_proxyoff`（含 `sudo /usr/local/sbin/xq-proxyctl off`）、`upgrade.py --install`/`--rollback` 和 PowerShell 的 `wsl --terminate`、`wsl --shutdown` 会切换整台 WSL 的网络、停止发行版或改动已安装的文件：由使用者在自己的终端执行，不要在依赖本机网络的会话（例如经本机 TUN 联网的 Codex、Claude Code 会话）中执行。

## 1. 获取材料，不复制运行状态

在目标 WSL 的 Linux 主目录克隆本仓库，不在 Windows 挂载盘中运行安装器。下文引用这些材料的命令都通过变量 `XQ_WSL_TUN` 指向仓库中的 `WIKI/WSL_TUN` 目录：

```bash
git clone https://github.com/soloxyq/vpsinit.git "$HOME/vpsinit"
XQ_WSL_TUN="$HOME/vpsinit/WIKI/WSL_TUN"
cd "$XQ_WSL_TUN"
sha256sum -c SHA256SUMS
```

`SHA256SUMS` 中的路径相对 `WSL_TUN` 目录，因此要在该目录执行校验。`XQ_WSL_TUN` 是普通 shell 变量：重新打开终端后（包括第 3 节完整重启之后），先重新执行上面第二行；仓库放在其他位置时，按实际路径设置。

材料最早在第 6 节使用。若目标 WSL 暂时无法直连 GitHub，可先完成第 2–4 节，再让克隆显式使用第 4 节的 Karing 入口，随后照常执行上面其余三行；目标系统没有 `git` 时，可把 `git` 加入第 4 节的安装命令：

```bash
git -c "http.proxy=$XQ_BOOTSTRAP_PROXY" clone https://github.com/soloxyq/vpsinit.git "$HOME/vpsinit"
```

从其他机器复制时，复制在 Linux 中得到的完整克隆；Windows 版 Git 可能把换行改为 CRLF，导致校验失败。

`WSL_TUN` 中的控制器是本地 DNS 接管版本的 **2026-12-10 修订 F**（`xq-proxyctl` sha256 `2286fa54b7c1151040aa4abb5abd48150db2792ab3b18e9fc9b179a4d71fa66d`，其余三个受管文件与修订 D 相同；通过离线、命名空间、变异测试与独立代理审查后，已于 2026-12-10 15:47 从修订 D 直接部署到 `workpcchris` 并通过 OFF/ON、`check`、`status --upstream` 与 ON 状态下重启的 `boot-off` 验收，`workpcchris` 现在运行它，原机器 2026-12-11 07:16（America/Los_Angeles）也从 2026-11-28 修订直接升级到它并通过验收（见第 12 节末尾），见[配套脚本说明的“2026-12-10 修订 F”](scripts/xq-proxy/README.md#2026-12-10-修订-f)）。修订 F 在同日的修订 E 之上删掉 2026-11-28 之前的迁移代码（旧版 TUN resolver 的恢复、DNS 入口 1053 → 40 的迁移、旧形态 `18402` 的替换），按本指南安装或升级的机器上行为不变。修订 E（`xq-proxyctl` sha256 `b326a0d8d087cba04af7036d57c6803bf348769b5a6889ce0c610928c29d968f`，没有单独部署，改动都在修订 F 中，见[配套脚本说明的“2026-12-10 修订 E”](scripts/xq-proxy/README.md#2026-12-10-修订-e)）在修订 D 的基础上新增 `sudo xq-proxyctl check`（退出码 0 为 ON 且健康，1 为有问题但防直连规则已核实、不会直连，2 为无法确认没有直连，3 为 OFF，4 为控制锁被占用而跳过），以及默认 DNS 探测失败时以核心账号绕过核心、经 Karing 探测上游并复测，判断故障在 Karing 或节点还是在核心（`sudo xq-proxyctl status --upstream` 单独探测）。修订 D 为 2026-12-09 部署的一版（`xq-proxyctl` sha256 `51cacb56db500d114e9b97d72b052b5972b6aab75be17d5c1d58de864e0d5712`，`xq-proxy.service` `db2771ef112ad6a1b4f54ca3ef74dc13cc2bd0fdf14edba84823f9592ff19bab`，`proxy.bash` 和启动复位单元与修订 B 相同；通过离线、命名空间、变异测试与独立代理审查后，已于 2026-12-09 19:06 部署到 `workpcchris` 并通过 OFF/ON、`SIGHUP` 与冷启动 `boot-off` 验收，运行至 2026-12-10 15:47，见[配套脚本说明的“2026-12-09 修订 D”](scripts/xq-proxy/README.md#2026-12-09-修订-d)）。修订 D 在修订 C 的基础上：核心从标准输入读配置，`SIGHUP` 不再让它重建 TUN；干净 ON 前的 DoH 预检改发 `POST`；配置中重复的键算偏离；OFF 状态分清“存在残留”和“无法核实”，报告挡住开启的 `xq-tun` 接口，`--quick` 不把别人的路由算作残留。修订 C 为 2026-12-09 先部署的一版（`xq-proxyctl` sha256 `072373a8e6c1f20ae80e5548fd6d4fce1e8603924bad48922b442a1075e6cf9a`，其余三个受管文件与修订 B 相同；2026-12-09 15:55 部署到 `workpcchris` 并通过验收，19:06 升级到修订 D，见[配套脚本说明的“2026-12-09 修订 C”](scripts/xq-proxy/README.md#2026-12-09-修订-c)）。修订 C 在修订 B 的基础上：损坏 `state.json` 改名留存后的 OFF 先停止 DNS 改写再删映射；`upgrade.py` 的失败记录挡住升级，直到 `--rollback` 核验后收尾；`tests/host-accept.py` 的防直连 TCP 按证据判定。修订 B 为 2026-12-05 修订（`xq-proxyctl` sha256 `a77a5d894e086bff364f2dbdecb58ebec5a6fded1f677ef194e0f70be7b1d882`，`proxy.bash` `1a42807ada7fdd57cc6417cec032ef1c4a746ada072efbb6d3e1203b263558c0`，`xq-proxy.service` `a8eeb9fecf9561930aa1fadbad0abfcd9454ffa2dd1a0af7a7ff05684ce586eb` 与 `xq-proxy-boot.service` 都与修订 A 相同，其余文件见 `SHA256SUMS`），见 [配套脚本说明](scripts/xq-proxy/README.md)。修订 B 在 2026-12-04 修订 A（`xq-proxyctl` `6b45c3c2…`、`proxy.bash` `d20218c9…`）的基础上新增：损坏 `state.json` 的 OFF 恢复凭据跨中断持久化、可重入；`systemctl show` 精确校验核心 `ActiveState`/`SubState`，查询出错或处于过渡态时不再误报干净 OFF；`status` 独立检查 `xq-proxy-boot.service` 的启用状态；普通用户免 `sudo` 执行 `xq-proxyctl fingerprint`、`status --fingerprint`/`--quick`（`proxy.bash` 的 `xq_proxystatus` 相应支持 `--local`/`--quick`/`--fingerprint`）；`upgrade.py` 新增只读 `--list` 盘点备份。修订 A 在 2026-11-28 修订的基础上新增：核心配置显式拒绝公网 ICMP（消除 gVisor 假 ping 通）；干净 OFF 开启前经 Karing 执行全链路 DoH 预检（`DOH_PROBE`）并校验同名 `xq-tun`；`status` 增加内核实际选路核查（`ip route get`）、部署文件权限/符号链接巡检、`--local` 与 `--fingerprint` 选项，并在 `nft` 查询失败时明确区分“无法核实”与“缺失”；`prepare` 单次读入并校验核心配置内容，修复式 ON 先校验再落盘，`state.json` 损坏时改名留存并清理，消除多次核心 UID 变更后的 `18401` 孤儿规则；`xq-proxy.service` 改为 `Restart=always` 加指数退避（2s→60s，保留 `ConditionPathExists`）；`proxy.bash` 的 `xq_proxyon` 返回码以控制器为准、出口查询优先 `icanhazip.com` 并补清 `ftp_proxy`/`FTP_PROXY`；新增普通用户只读宿主验收脚本 `tests/host-accept.py`。它完整保留 2026-11-28 修订的改动（TUN 只接管 WSL 自己的网络命名空间，Docker 等转发流量不接管；ON 时私网地址直连、Windows 经 WSL IP 可访问 WSL 服务；策略规则 18388/18389 兜底 DNS；`prepare`/`attach` 核心启动记录与宿主命名空间检查；`xq_proxyoff` 关闭成功后返回 0、`xq_proxystatus` 拒绝未知参数）、2026-11-27 修订的改动（特权 DNS 入口 `127.0.0.1:40`、常驻 IPv4 黑洞路由、`boot-off` 启动门槛与控制器标识、`upgrade.py` 原地升级）以及 2026-11-15 修订的两处改动（干净 OFF 先预检后改网络、仅迁移旧版 TUN resolver 时依赖原 DNS 备份）。2026-12-04 修订 A 通过了全部离线套件、70 个单点变异体（100% 杀死）和隔离网络命名空间测试（第 7 节），并在本机完成了原地升级、回滚演练、再升级、`host-accept.py`（OFF 12 PASS / ON 21 PASS）以及 ON 状态下 `wsl --shutdown` 冷启动 `boot-off` 复位（冷启动后首次 ON 前的 OFF 直连联网与第二终端检查当次没有记录，2026-12-09 16:01 修订 C 冷启动后补做，见第 12 节）。2026-12-05 修订 B 通过了离线套件（控制器 180、升级器 82、安装器 27、`proxy.bash` 8、`host-accept.py` 46 项）、20 个单点变异体（100% 杀死）和隔离网络命名空间测试，并在本机按第 12 节原地升级（OFF 13 PASS / ON 22 PASS）；两个单元未变，修订 B 控制器的 `boot-off`（`controller a77a5d894e08`）没有观察到：下一次重启之前已升级到修订 C。历史记录：原机器此前于 2026-11-28 02:18 按第 12 节从 2026-11-14 版本升级到 2026-11-27 修订，于 2026-11-29 00:33 升级到 2026-11-28 修订（`a744affb0ad6…`），于 2026-12-11 07:16 从它直接升级到修订 F。新 WSL 按第 1–11 节安装的就是当前修订，第 8、9 节的验收不能省略；已经运行本方案的机器按第 12 节升级。

不要改用 `WIKI-WSL-replay-2026-11-13.tar.gz` 迁移包或其他旧副本：旧控制器 ON 时改写 `/etc/resolv.conf`，WSL 重建该文件后，DNS 会被它自己的防直连规则拒绝。

不要覆盖目标机器上已有的同名目录，先备份或换目录。仓库只含文档和程序副本；不要复制原机器的 `/var/lib/xq-proxy`、`/run` 标记、现成 DNS 备份、`.credentials.json`、`auth.json`、完整私人 Codex 配置或整个用户主目录。

如果“另一套 WSL”是在**同一台 Windows 上的第二个发行版**，先确认网络是否与原发行版共享。共享同一网络命名空间时不要重复部署第二套，应使用唯一的管理入口或先建立独立网络；原发行版暂时 OFF 不代表重复部署安全。检测到现有 `xq-tun`、XQ 防火墙或保留路由时，安装器会拒绝；不要删除这些冲突来强行安装第二套，它们可能属于原发行版。共享网络命名空间时，原发行版在 ON 状态下被停止而 WSL 虚拟机仍在运行，它的规则和路由会留在共享的命名空间里，直到它再次启动并执行启动复位（按规则推断；2026-11-28 原机器的重启属于这种情形，残留是按 `boot_id` 不变、`dummy0` 仍在推断的，见第 9 节）；按规则推断，其间其他发行版的网络会失败关闭（未核实：原机器当时没有其他发行版在运行，`/mnt/wsl` 下只有 `resolv.conf`）。原发行版 ON 期间，共享这个网络命名空间的其他发行版发出的流量同样被接管；其中 UID 与代理核心相同的进程被当作核心，只能到达 Karing（失败关闭，见第 10 节）。

## 2. 准备 Windows 和 Karing

以下两条命令在 **Windows PowerShell** 执行：

```powershell
wsl --version
wsl --list --verbose
```

确认目标发行版的 VERSION 为 2，并记住它的准确名称。下文示例名称 `Ubuntu` 必须按目标机器实际修改。

在目标 Windows 的 Karing 中：

1. 连接你选择的可用节点。
2. 在“设置 → 端口”确认并配置 **全代理端口 4066**。规则端口、全直连端口不能替代它。
3. 开启允许 WSL/其他主机访问该代理的网络共享设置，使服务能通过 Windows 的 WSL 网关地址访问。
4. Windows 防火墙应允许对应 WSL 来源访问 Karing。SOCKS UDP 中继使用动态 UDP 端口，仅放行 TCP4066 不代表 UDP 已可用；按应用和实际 WSL 来源范围设置规则，不需要关闭整个防火墙。
5. ON 时私网地址直连：WSL 中代理核心以外的每个 UID 都能直接访问 Windows 宿主、局域网和容器的任何端口，包括 Karing 的其他入站端口、它的控制 API（如果不只监听 loopback），以及 Windows 上其他的代理、VPN 或 DNS 服务；经这些入口的流量按它们自己的策略走，不经 4066 的节点。建议收紧 Windows 一侧：只向 WSL 的 vEthernet 开放 4066，其他端口不开“允许局域网”，控制 API 只绑定 `127.0.0.1`，或在 Windows Defender 防火墙中给 vEthernet (WSL) 加入站规则。

当前归档开关固定使用 4066。若新机器必须使用另一个端口，需要同时审查控制器与显示说明后重新校验；安装器不会猜测或自动改 Karing 配置。

本方案在 WSL 内运行 TUN，不要求开启 Windows Karing 的 TUN。安装期间需要 Karing 上游可用。[Karing 端口说明](https://karing.app/en/tutorial/lan)

## 3. 设置 WSL 基础配置并完整重启

下面开始在 **目标 WSL 的非 root Linux 用户**中操作，该用户需要 `sudo` 权限：

```bash
id
cat /etc/os-release
uname -m
```

备份并编辑：

```bash
sudo cp -a /etc/wsl.conf "/etc/wsl.conf.before-xq-$(date +%Y%m%d-%H%M%S)"
sudoedit /etc/wsl.conf
```

若文件原本不存在，跳过备份命令。按现有节合并下列字段，不要重复创建同名节；原有 `[user]` 和其他自定义设置保留。

```ini
[boot]
systemd=true

[time]
useWindowsTimezone=false

[interop]
enabled=false
appendWindowsPath=false

[automount]
enabled=true
root=/mnt/
```

保存工作，在 **Windows PowerShell** 完整停止目标发行版：

```powershell
wsl --terminate Ubuntu
```

重新打开目标 WSL，再检查：

```bash
cat /proc/1/comm
wslinfo --networking-mode
test -c /dev/net/tun && printf 'TUN device OK\n'
ip -4 route
printf '%s\n' "$PATH" | tr ':' '\n'
```

预期 PID 1 为 `systemd`，网络模式为 `nat`，TUN 设备存在，Windows PATH 不再自动注入。若系统没有 `wslinfo` 或相关能力，先在 Windows 侧更新 WSL，再重新检查。

如果 Windows 侧已有 `.wslconfig` 将网络改为 mirrored，不要直接套用本控制器；切换 NAT 会影响该 Windows 主机上的 WSL 网络，应先评估再手动修改并完整重启。[微软 WSL 配置](https://learn.microsoft.com/en-us/windows/wsl/wsl-config)

不需要因为禁用互操作就取消 Windows 磁盘挂载。不要把 `WSLInterop` 的共享 binfmt 注册状态单独当作是否允许 Windows 程序的证明；详见 [2026-11-13 复查报告](2026-11-13-复查报告.md) 的“WSL 互操作检查标准更正”一节。

## 4. 先建立安装用代理，再安装依赖

TUN 尚未安装，因此下载阶段显式指定 Karing，不依赖 `sudo` 继承代理变量。每次重新打开终端后，如还在安装阶段，重新执行本段变量设置以及第 1 节的 `XQ_WSL_TUN`：

```bash
XQ_BOOTSTRAP_HOST="$(ip -4 route show default | awk '{for (i=1;i<NF;i++) if ($i=="via") {print $(i+1); exit}}')"
test -n "$XQ_BOOTSTRAP_HOST"
XQ_BOOTSTRAP_PROXY="http://${XQ_BOOTSTRAP_HOST}:4066"
printf 'Karing 安装入口：%s:4066\n' "$XQ_BOOTSTRAP_HOST"
```

这里是普通变量，不是全局网络接管。不要写死旧机器的 `172.21.32.1`。

安装基础依赖：

```bash
sudo apt-get -o "Acquire::http::Proxy=$XQ_BOOTSTRAP_PROXY" -o "Acquire::https::Proxy=$XQ_BOOTSTRAP_PROXY" update
sudo apt-get -o "Acquire::http::Proxy=$XQ_BOOTSTRAP_PROXY" -o "Acquire::https::Proxy=$XQ_BOOTSTRAP_PROXY" install -y ca-certificates curl python3 iproute2 nftables conntrack locales tzdata util-linux passwd file
```

`iproute2` 提供 `ip` 和 `ss`；`util-linux` 提供 `runuser` 和安装器做路由探测用的 `unshare`；`conntrack` 提供 `/usr/sbin/conntrack`，用于 ON 前检查连接跟踪资源、OFF 时精确清理本功能的 DNS 映射和 DNS zone 中本功能留下的连接。控制器只按绝对路径调用工具（`/usr/sbin/ip`、`/usr/sbin/nft`、`/usr/bin/ss`、`/usr/bin/systemctl`、`/usr/sbin/runuser`、`/usr/bin/python3`、`/usr/sbin/conntrack`），不在 `PATH` 中查找；缺少其中任何一个时安装器拒绝安装，缺少 conntrack 时控制器拒绝开启。

通过 Karing 查询一次出口，确认代理可达以及所选线路符合你的需求：

```bash
curl --disable --fail --show-error --connect-timeout 5 --max-time 15 --proxy "$XQ_BOOTSTRAP_PROXY" --noproxy '' https://www.cloudflare.com/cdn-cgi/trace
```

观察 `ip=` 和 `loc=`。这只是安装前的单次代理查询，不代表此时整台 WSL 已走 TUN。

如要同时复现当天系统升级，先阅读目标机器升级计划，再决定执行：

```bash
apt -s dist-upgrade
sudo apt -o "Acquire::http::Proxy=$XQ_BOOTSTRAP_PROXY" -o "Acquire::https::Proxy=$XQ_BOOTSTRAP_PROXY" dist-upgrade
sudo dpkg --audit
sudo apt-get check
```

## 5. 设置默认英文和洛杉矶时区

```bash
locale -a
```

若没有 `en_US.utf8`，用 `sudoedit /etc/locale.gen` 确保存在未注释的 `en_US.UTF-8 UTF-8` 行，再运行：

```bash
sudo locale-gen
```

设置系统默认值和时区：

```bash
sudo update-locale LANG=en_US.UTF-8 LANGUAGE=en_US:en LC_ALL
sudo timedatectl set-timezone America/Los_Angeles
sudo dpkg-reconfigure -f noninteractive tzdata
```

在用户自己的 `~/.bashrc` 交互式判断之后、所有代理函数之外加入下列两行；存在则修改原行，不重复追加：

```bash
export LANG="en_US.UTF-8"
export LANGUAGE="en_US:en"
```

验证：

```bash
unset LC_ALL
source ~/.bashrc
locale
env -u TZ date '+%Y-%m-%d %H:%M:%S %Z %z'
readlink -f /etc/localtime
```

`LC_ALL` 留空正常，各分类继承 LANG。不要永久强制 LC_ALL，也不要把语言设置放进 `xq_proxyon`。

`update-locale` 的默认文件位置随发行版版本而异；本机 `/etc/default/locale` 是到 `/etc/locale.conf` 的链接。保留目标机器原有布局，不要手动复制本机文件替换它的链接。

## 6. 下载并校验 sing-box

当前归档已验证的包是 amd64 的 sing-box **1.14.4**。下载器通过显式 Karing 代理下载官方资产，验证固定 SHA256 和 Debian 包名/版本/架构；它不会安装或更改网络。

```bash
python3 "$XQ_WSL_TUN/scripts/xq-proxy/download-core.py" --proxy "$XQ_BOOTSTRAP_PROXY"
```

然后安装已经校验的本地包：

```bash
sudo apt-get -o "Acquire::http::Proxy=$XQ_BOOTSTRAP_PROXY" -o "Acquire::https::Proxy=$XQ_BOOTSTRAP_PROXY" install -y "$HOME/.cache/xq-proxy-deploy/sing-box_1.14.4_linux_amd64.deb"
sing-box version
```

不要开启包自带的 `sing-box.service`；本套流程使用单独的 `xq-proxy.service`。不要直接替换为最新版再假定配置兼容。若包下载失败，检查 Karing/GitHub 连接，不跳过 SHA256 检查。

ARM64 不能安装这个 amd64 包；本指南尚未在 ARM64 上验收，需另选匹配的官方包和校验值。[sing-box 安装说明](https://sing-box.sagernet.org/installation/package-manager/)

## 7. 安装配套控制器与 shell 函数

先运行五组无需 root、无需网络的离线回归测试：

```bash
cd "$XQ_WSL_TUN/scripts/xq-proxy"
python3 -I -B test_dns_reliability.py
python3 -I -B tests/test_install.py
python3 -I -B tests/test_upgrade.py
python3 -I -B tests/test_proxy_bash.py
python3 -I -B tests/test_host_accept.py
```

它们只使用临时目录和模拟命令层，每组最后都应显示 `OK`。`test_dns_reliability.py` 测控制器；`tests/test_install.py` 演练安装器的文件写入，包括同一账号的进程在家目录里换入符号链接的竞态；`tests/test_upgrade.py` 演练第 12 节的 `upgrade.py`；`tests/test_proxy_bash.py` 测 `proxy.bash` 的函数和退出码；`tests/test_host_accept.py`（2026-12-04 修订 A 新增）测只读宿主验收脚本。2026-12-04 修订 A 的结果分别为 176、27、81、8、44 项全部通过（2026-11-28 修订历史记录为前四组 159、23、76、8 项通过）。

建议再运行隔离网络命名空间测试。它在新建的、只有 `lo` 的临时网络命名空间中用 `scripts/xq-proxy` 里的控制器安装真实的 nftables 规则和路由，检查当前内核能否完成 DNS 接管（入口 `127.0.0.1:40`、只认核心的应答）、DNS 映射清理、核心连接的收尾、黑洞路由和故障时防直连，以及私网直连、Windows 发起的连接的回包、Docker 式网桥（不经 TUN）、IPv6 私网和源路由包的拒绝；systemd、核心和 Karing 由替身代替。它拒绝在宿主网络命名空间中运行，开头打印所测控制器和测试自身的 sha256（控制器应为当前 2026-12-09 修订 D 的 `51cacb56…`，修订 C 为 `072373a8…`，修订 B 为 `a77a5d89…`，2026-12-04 修订 A 为 `6b45c3c2…`，2026-11-28 修订为 `a744affb…`，测试自身见 `SHA256SUMS`），不改宿主的路由、resolver 或服务。它只建 veth 对、网桥和 TUN 三种设备，建第一个设备之前先确认这三种驱动已内建或已加载，并打印一行 `links: …`（例如 `links: veth (built in), bridge (loaded), tun (loaded)`）；有一种既没有内建也没有加载时拒绝运行（`Refusing to create links whose driver is neither built in nor loaded: …`），因为第一次使用时自动加载的模块可能在宿主建出自己的设备。2026-11-27 修订的测试用 dummy 设备，首次运行可能因此在宿主留下未启用、无地址的 `dummy0`；后续修订的测试不会。有两种形态：

```bash
cd "$XQ_WSL_TUN/scripts/xq-proxy"
unshare --user --map-root-user --net python3 -I -B tests/netns-check.py
sudo unshare --net python3 -I -B tests/netns-check.py
```

无 root 形态（`unshare --user …` 一行）不需要 sudo，但需要系统允许普通用户建立用户命名空间；其中只映射了 uid 0 一个 UID，需要核心和应用同时是不同真实 UID 的那组 DNS 检查（`exercise`）会跳过，并输出一行 `SKIPPED (rootless, uid 0 is the only UID): …`。root 形态（`sudo unshare --net …` 一行）运行全部组。每项检查通过时输出一行 `PASS:`；任何一项失败都会报错退出。桥接的 IPv4 不经过 inet forward 钩子时（`br_netfilter` 没有加载，或 `net.bridge.bridge-nf-call-iptables` 不是 1），`docker_bridge` 组跳过其中一项对照，输出 `SKIPPED: bridged IPv4 does not pass the inet forward hook here (…)`。2026-12-04 修订 A：root 形态 44 行 PASS、0 行 SKIPPED；无 root 形态 39 行 PASS、1 行 SKIPPED（`exercise`）；都退出 0（2026-11-28 修订历史记录：root 41 PASS、无 root 36 PASS / 1 SKIPPED）。失败时不要继续安装，先确认内核以及 `nft`、`conntrack` 是否可用。

再从目标用户的终端运行只读前置检查：

```bash
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/install.py" --check
```

安装器以隔离模式 `python3 -I` 运行（与它首行的 `#!/usr/bin/python3 -I` 一致），`--check` 不改任何东西，检查这些项目：

- 环境：标准 WSL2 内核、PID 1 为 systemd、安装器与 PID 1 在同一个网络命名空间中（在 `unshare --net` 或容器里运行会被拒绝：`Not in the network namespace of PID 1: …`）、NAT 网络、`/dev/net/tun`、官方 sing-box 1.14.4（含 `with_gvisor`）、依赖命令（含 `ss`、`unshare`），以及第 4 节列出的控制器按绝对路径调用的工具。
- DNS 入口与核心单元：`net.ipv4.ip_unprivileged_port_start` 必须大于 40（内核默认 1024），TCP/UDP 端口 40 上没有任何监听；归档的 `xq-proxy.service` 的 `AmbientCapabilities=` 和 `CapabilityBoundingSet=` 各只设一次，都含 `CAP_NET_ADMIN`、`CAP_NET_RAW` 和 `CAP_NET_BIND_SERVICE`，并各只有一行 `ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare` 和 `ExecStartPost=+/usr/local/sbin/xq-proxyctl attach`（以 root 执行，不带忽略失败的 `-`）。
- 原 DNS：按 glibc 的读法读 `/etc/resolv.conf`（`nameserver` 必须在行首，地址必须整体可解析，只用前 3 个被接受的 nameserver；行首有空格或带 CRLF 行尾的条目不算），其中至少一个是 IPv4，且不是旧版 TUN resolver。
- 冲突与残留：已有控制器、两个单元及其 drop-in 和启用链接、旧的 health 单元、`~/.config/xq/proxy.bash`、`/run/xq-proxy-enabled`、控制锁目录 `/run/xq-proxyctl` 或旧控制锁 `/run/lock/xq-proxy.lock`、`xq-proxy` 账号或组、已有的 `xq_proxy` 表、`xq-tun`、控制器保留的优先级上的策略规则（IPv4 18388–18395、18400–18402，IPv6 18388–18392、18402；报 `Reserved policy routing priority is already in use (…)`）、表 `20260` 中的路由、与 `172.30.255.0/30` 重叠的路由、启用或运行中的包自带 `sing-box.service`、`.bashrc` 中已有的 XQ 函数，任何一项都拒绝。
- 目录：通往 `/usr/local/sbin`、`/etc/systemd/system`、`/var/backups`、`/etc`、`/var/lib` 的每一级目录都必须是 root 所有、组和其他用户不可写、不是符号链接；目标账号的家目录及已存在的 `~/.config`、`~/.config/xq` 必须归该账号所有、其他用户不可写（组可写只允许是该账号的主组）、不是符号链接，且位于只有 root 能改的目录之下；`~/.bashrc` 必须是该账号所有的普通文件。这比 2026-11-15 修订严格。
- 内核：用 `nft --check` 试载控制器的两种防直连规则（含 `core_mark` 链、raw 优先级的 DNS zone 链、inet 输出 NAT、地址区间集合、路由头和 IP 选项匹配），并在一个临时的 `unshare --net` 网络命名空间里试加控制器的各种策略规则（`iif`、`to`、`uidrange`、`ipproto`/`dport` 和 `unreachable`）、黑洞路由和 IPv6 unreachable 路由；这个命名空间随进程消失，宿主网络不变。

检查通过时输出 `Preflight PASS: WSL2 NAT, systemd, TUN, sing-box 1.14.4, conntrack, DNS interception guard, routing; privileged DNS entry port 40; no XQ, DNS port or conntrack mark/zone conflicts.`，最后一行为 `Read-only check complete. Karing reachability is checked separately in the guide.`。它采用首次安装模式，拒绝覆盖原控制器、同名服务、已有 `.bashrc` 函数或运行状态；不要通过删除冲突项来绕过检查。已经运行本方案的机器会在这里被拒绝（`Fresh installation only; existing files must be reviewed manually: …`），应改按第 12 节升级。

DNS 接管资源是指：其他 nft 规则不能使用 conntrack mark/zone（控制器占用 zone `20262`、DNS 标记 `0x02000000` 和核心连接标记 `0x04000000`；iptables 规则不在自动检测范围内，包括 iptables-nft 兼容层的 CONNMARK、CT --zone、connmark，需自行确认），conntrack zone `20262` 在首次安装时必须为空，DNS 入口端口 `40`（TCP/UDP）不能被其他程序占用。每次从 OFF 开启时，控制器在改动网络之前也会做同类检查，冲突时拒绝开启；同样不要删除其他程序的规则或进程来强行开启。

检查通过后安装：

```bash
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/install.py"
source ~/.bashrc
xq_proxystatus
```

安装器先重做上面的全部检查，然后：

- 自动创建非登录用户 `xq-proxy`，由系统分配 UID，**不固定为 999**。
- 安装 root 所有的控制器、两个 systemd 单元，以及用户自己的 `~/.config/xq/proxy.bash`。核心单元 `xq-proxy.service` 给核心 `CAP_NET_ADMIN`、`CAP_NET_RAW` 和绑定特权端口 40 所需的 `CAP_NET_BIND_SERVICE`，并在核心启动之前以 root 执行控制器的 `prepare`（在 `/run/xq-proxyctl/core.json` 记下这次启动），核心运行之后以 root 执行 `attach`（核对这份记录后附加路由）。
- 每个文件先在同一目录中独占创建临时文件，经它自己的文件描述符设好属主和权限、刷入磁盘后再改名替换；途经的目录都不跟随符号链接打开，家目录里的写入不会被该账号的进程重定向到别的文件。
- 备份原 `.bashrc`，只增加一次加载函数的入口。
- 用 `systemd-analyze verify` 检查两个单元，`daemon-reload` 后核对 systemd 已加载的核心单元带上面三项能力、以 root 执行 `prepare` 和 `attach`，且 `NeedDaemonReload=no`；不符时报 `Unexpected core unit after daemon-reload (…)` 并停止。
- 仅启用完整启动默认 OFF 的复位服务；不启动 TUN、不改 DNS/路由/防火墙，也不装定时器。
- 输出备份目录和安装清单。初始状态应为 OFF：`xq_proxystatus` 显示 `代理状态：已关闭（恢复原网络）` 并返回 0。

安装失败时按输出的 `/var/backups/xq-proxy-before-install-.../installation.json` 检查已完成的文件步骤和原 `.bashrc` 备份。安装器不做破坏性的自动清理；部分安装后应先核对清单，不直接反复运行首次安装。

首次 ON 会按目标机器动态生成 `/etc/xq-proxy/sing-box.json`（含本地 DNS 入口 `127.0.0.1:40`）和运行状态。**不要从旧机器复制这些已生成文件。**

## 8. 在目标机完成 ON/OFF 验收

先在明确的 OFF 状态验证原网络。如果原网络原本不通，应先处理基础网络，不能用开启代理掩盖 OFF 不可用：

```bash
xq_proxystatus
ls -l /etc/resolv.conf
cat /etc/resolv.conf
getent ahostsv4 ip.sb
curl --disable -4 --connect-timeout 5 --max-time 15 https://icanhazip.com
```

记下 resolver 的链接和 `nameserver`。它由 WSL 管理，ON 和 OFF 都不应把它改成 `172.30.255.2`。

`xq_proxystatus` 的首行和退出码（之后用 `echo $?` 查看）对应如下；返回 1 时逐行看 `检查异常：`，按末尾的 `建议执行：` 处理（详见第 10 节）：

| 首行 `代理状态：…` | 含义 | 退出码 |
| --- | --- | --- |
| `已开启（公网经代理；私网直连）`，并有 `默认 DNS 连通性：成功…` | ON 完整，默认 DNS 探测成功 | 0 |
| `已开启（公网经代理；私网直连）`，但有 `配置完整，但默认 DNS 探测失败…` | 规则和路由完整，经 Karing 的 DoH 探测失败（修订 E 起其后有上游探测和 `判断：` 行，见第 10 节） | 1 |
| `ON，但配置异常` | ON 有故障，或开启尚未完成（`检查异常：开启尚未完成…`，或 `检查异常：上一次 xq_proxyon 没有完成；核心随后已启动并附加路由…`） | 1 |
| `已关闭（恢复原网络）` | 干净的 OFF，可以从这里开启 | 0 |
| `OFF，但无法核实是否还有残留` | `nft` 无法列出规则表，不能确认防直连规则是否已清理 | 1 |
| `OFF，但存在残留配置` | 本功能的核心、防直连规则表、策略规则、路由、DNS 映射或运行期标记仍在（规则、路由和映射带计数），或无法列出 | 1 |
| `OFF，但开启会被拒绝` | 本功能没有残留，但 conntrack zone `20262` 中有不属于本功能的连接 | 1 |

开启前确认 Windows 上的 Karing 正在运行。从干净的 OFF 开启时，控制器先做只读检查，全部通过后才改动网络：conntrack 可用，其他 nft 规则没有使用 conntrack mark/zone，zone `20262` 中没有别人的连接；端口 40 上没有不属于核心的监听；控制器保留的策略路由优先级（IPv4 18388–18395、18400–18402，IPv6 18388–18392、18402）和表 `20260` 没有被别人占用；`net.ipv4.ip_unprivileged_port_start` 大于 40；systemd 已加载的 `xq-proxy.service` 带 `CAP_NET_BIND_SERVICE`、以 root 执行 `prepare` 和 `attach`，且 `NeedDaemonReload=no`；按 glibc 的读法，resolver 的前 3 个 nameserver 中有 IPv4（一个可用的 nameserver 都没有时，glibc 用默认的 `127.0.0.1`，ON 同样接管它）；以 `xq-proxy` 用户（`runuser -u xq-proxy -- /usr/bin/python3 -I -c …`）对 Windows 网关的 4066 端口做 SOCKS5 握手；`sing-box check` 校验生成的配置。任一项失败时 `xq_proxyon` 返回 1，报错以 `；未改变网络` 结尾。例如 Karing 没有运行、端口不通，或 4066 上应答的不是无认证 SOCKS5 时（网关地址因机器而异）：

```text
xq-proxy: Karing 172.21.32.1:4066 SOCKS5 握手失败：ConnectionRefusedError: [Errno 111] Connection refused；未改变网络
```

此时仍是 OFF：没有写入 ON 标记，没有安装防直连规则，普通网络照常可用，不需要执行 OFF；`xq_proxystatus` 显示 `已关闭（恢复原网络）`。排除原因（按第 2 节检查 Karing 的端口和共享设置）后重新执行 `xq_proxyon` 即可。

开启并验证：

```bash
xq_proxyon
xq_proxystatus
ip -4 route get 1.1.1.1
ls -l /etc/resolv.conf
cat /etc/resolv.conf
getent ahostsv4 ip.sb
curl --disable -4 --proxy '' --noproxy '*' --connect-timeout 5 --max-time 15 https://www.cloudflare.com/cdn-cgi/trace
```

`xq_proxystatus` 正常时返回 0，关键行如下（IP 行因机器而异，默认 DNS 地址取自目标机的 `/etc/resolv.conf`）：

```text
代理状态：已开启（公网经代理；私网直连）
防直连：已开启
DNS 接管：应用 IPv4 TCP/UDP 53 → 127.0.0.1:40 → 代理 DoH；WSL 继续管理 resolver
配置检查：DNS 入口、接管规则、路由和运行版本正常
默认 DNS 连通性：成功（默认 DNS 10.255.255.254，example.com A）
```

`DNS 接管` 一行按内核实际加载的规则描述，不只看记录：规则表缺失、被改或停在只阻断形态时，这一行会如实改为“无”“未知”“未生效”或“暂停”。resolver 的写法让 glibc 每次先在被阻断的 IPv6 上失败一次、有 nameserver 永远不会被查询，或 glibc 找不到可用的 nameserver 而改用默认的 `127.0.0.1` 时，状态另有 `提示：` 行，这些不算异常。私网直连也可能带来 `提示：` 行，同样不改变退出码：Windows 宿主不在私网范围（`Windows 宿主机 … 不在私网范围内：Windows 发起的连接的回包会进入 TUN、被拒绝`）；物理网卡、`xq-tun` 和 `lo` 以外某个接口的 IPv4 网段不在私网范围（`…（<接口>）不在私网范围内：与它之间的回包和本机发起的连接会进入 TUN`）；IPv4 转发已开启，例如装了 Docker（`IPv4 转发已开启（例如 Docker）：容器和其他网络命名空间的流量与 DNS 不经代理（按设计）`）。

预期：普通用户访问公网走 `xq-tun` / 表 20260，访问私网地址（Windows 宿主、局域网、容器网段）经物理网卡直连；`/etc/resolv.conf` 与 OFF 时相同，仍是 WSL 自己的配置（例如指向 `/mnt/wsl/resolv.conf`、`nameserver 10.255.255.254`），**不是** `172.30.255.2`；`getent` 能解析；即使 curl 不读取代理变量，服务端报告的出口仍为所选代理出口。不要要求新机器的 IP 必须等于本机历史 IP。

再执行一次 `xq_proxyon`，并在前后各运行一次 `systemctl show -p MainPID --value xq-proxy.service`：核心健康时重复 ON 只重新装回规则和路由，不重启核心，两次的 PID 应相同。

ON 时，WSL 中核心以外所有 UID 发往任何 IPv4 地址 53 端口的 TCP/UDP DNS 都在网络层改送本地 `127.0.0.1:40`，再经 Karing 向 Cloudflare DoH 查询，发往私网 resolver 的也一样：策略规则 18388/18389 让本机发往 53 端口的流量查表 `20260`，排在私网直连的规则之前；防直连规则按查询原来的路由判断，只放行路由进 TUN（发往本机地址的经 `lo`）的查询。控制器不改写 `/etc/resolv.conf`。只接管 53 端口：mDNS、LLMNR、NetBIOS，以及发往局域网或 Windows 一侧 resolver 的 DoT/DoH 都直连；Docker 等其他网络命名空间的 DNS 不经代理（见第 10 节）。40 是特权端口，普通用户不能绑定，核心靠单元给的 `CAP_NET_BIND_SERVICE` 绑定（root 或带这项能力的进程仍可在核心停止的间隙监听并收到查询，见脚本说明的“已知限制”）；防直连规则只接受核心自己的 socket 从这个端口发出的应答，其他程序即使监听它，应答也会在 raw 链被丢弃；核心不在时，内核对改送的查询直接回 TCP RST 或 ICMP 错误，查询立即失败，不会回落到原 DNS。只存在于 Windows hosts 文件或内网 DNS 的名称在 ON 时不能解析。直接发往 systemd-resolved stub `127.0.0.53` 的查询同样被接管，得不到 resolved 本地合成的名称（如 `_gateway`、本机主机名，返回 NXDOMAIN；`resolvectl query` 经 D-Bus 询问 resolved，不受影响）；glibc 按 `hosts: files dns` 先查 `/etc/hosts`，主机名照常解析，实际影响小。`xq_proxyon` 只有在控制器报告配置完整且默认 DNS 探测成功时，才清理旧代理环境变量并查询公网出口（2026-12-04 修订 A 起返回码以控制器为准，两个第三方出口查询站点都暂时无应答时在 stderr 提示并仍返回 0；2026-11-28 修订时出口查询失败返回 1）。

下面的检查需要管理员读取规则，但不会切换网络：

```bash
sudo nft list table inet xq_proxy
ip -4 rule show
ip -6 rule show
ip -4 route show table 20260
ip -6 route show table 20260
ss -H -l -n -t -u sport = :40
sudo conntrack -L -f ipv4 --zone 20262
cat /proc/sys/net/ipv6/conf/xq-tun/disable_ipv6
```

`ip -4 rule show` 应有本功能的 18388、18389（`iif lo ipproto udp|tcp dport 53 lookup 20260`）、18390–18395（`iif lo` 到 `10.0.0.0/8`、`172.16.0.0/12`、`192.168.0.0/16`、`169.254.0.0/16`、`224.0.0.0/4`、`255.255.255.255` 的 `lookup main`）、18400（`iif xq-tun lookup main`）、18401（核心 UID 的 `uidrange … lookup main`）和 18402（`iif lo lookup 20260`）；`ip -6 rule show` 应有 18388、18389（发往 53 端口的为 `unreachable`）、18390–18392（`iif lo` 到 `fc00::/7`、`fe80::/10`、`ff00::/8` 的 `lookup main`）和 18402（`iif lo lookup 20260`）。`iif lo` 只匹配本机发出的流量（以及本机收到的包的反向路径检查），转发的流量（容器、其他网络命名空间）不匹配其中任何一条，按主路由表走。

nft 表应有 `lan_v4`、`lan_v6` 两个地址集合（即上面的私网范围）和 `dns_zone_output`、`core_mark`、`dns_nat_output`（含 `dnat ip to 127.0.0.1:40`）、`output` 四条链，没有 `forward` 链（2026-11-27 修订有）；`dns_zone_output` 的第一条规则丢弃“源端口 40、但 socket 不属于核心 UID”的应答（2026-11-28 原机器上它的计数为 0，核心的应答照常放行；拦截效果只在第 7 节的隔离测试中验证过），`core_mark` 给核心发起的连接加核心连接标记，使这些连接在 socket 关闭后由内核补发的收尾包仍按标记放行到 Karing。表 `20260` 的 IPv4 应有经 `xq-tun` 的默认路由和 `blackhole default metric 32760`：TUN 存在时前者优先，TUN 消失后，未绑定网卡的 IPv4 落入黑洞，不会回落到主路由表；IPv6 应为 `unreachable default`（metric 1024）。`ss` 应显示 `127.0.0.1:40` 上的 TCP `LISTEN` 和 UDP `UNCONN`；控制器只在这两个 socket 由核心单元的主进程（MainPID）独占、且 socket 的 UID 是记录的 `xq-proxy` UID 时才认为入口属于核心，不信任 `ss` 行尾的进程名或 cgroup 文本。刚有 DNS 查询时，conntrack 能列出本功能 zone 中回复方向为 `127.0.0.1` 端口 `40` 的映射，没有近期查询时为空也正常。最后一条命令应输出 `1`：`attach` 先核对 DNS 入口和防直连规则，第一次查到核心的 TUN 就关闭它的 IPv6，此后内核不再在它上面产生 IPv6 包。最早的一个挡不住：核心启用 TUN 时内核立即为它生成一个 IPv6 路由器请求（RS），早于控制器关闭 IPv6（按大小和计数推断，没有抓包）。2026-11-28 修订起由 `output` 链的第 5 条（`meta nfproto ipv6 oifname "xq-tun" counter drop`）把它丢弃并单独计数，没有发出，不是泄漏，最后一条 `reject` 不再因此增长（2026-11-29 在原机器上见到：两次核心启动后第 5 条各计 1 个 48 字节的包，最后一条 `reject` 为 0）。2026-11-27 修订没有第 5 条：2026-11-28 原机器核对过的两次核心启动（02:18:43、03:20:14）后，最后一条 `reject` 都多计 1 个 48 字节的包，`/proc/net/dev_snmp6/xq-tun` 中 `Ip6OutRequests` 为 1、`Ip6OutTransmits` 为 0；这一归属是按包的大小和计数推断的，没有抓包。

`output` 链共 20 条规则，按顺序（UID 999、`172.21.32.1` 和 `eth0` 是原机器的值；完整文本见[部署记录](WSL-全流量代理部署记录.md)的“2026-11-28 修订（2026-11-29 部署到本机）”）：

| 第几条 | 规则（摘要） | 作用 |
| --- | --- | --- |
| 1 | 经 `lo`、源 `127.0.0.1:40`、DNS zone 和 DNS 标记的回复方向 → accept | 核心对改送查询的回答 |
| 2 | TCP/UDP 目的端口 53、出口不是 `xq-tun` → reject | 既没有改送、也不进 TUN 的 DNS |
| 3 | 出口 `lo` → accept | loopback |
| 4 | IPv4、出口 `xq-tun` → accept | 进 TUN 的流量，含被改送的查询 |
| 5 | IPv6、出口 `xq-tun` → drop | TUN 只走 IPv4；例如 TUN 启动时的 RS |
| 6、7 | 核心 UID 到 Karing 的 TCP 4066 和 UDP → accept | 核心到 Karing 的连接和 SOCKS UDP 中继 |
| 8–10 | 带 IPv6 路由头，或带 IPv4 LSRR/SSRR 选项 → reject | 源路由包：私网放行只看第一跳 |
| 11、12 | 核心以外的 UID 到 `@lan_v4`、`@lan_v6` → accept | 私网直连 |
| 13 | 其余核心以外的 UID → reject | 公网直连，包括绑定物理网卡的 socket |
| 14 | 核心 UID 的其余流量 → reject | 核心只能经 loopback、TUN 和到 Karing 的两条出去 |
| 15–17 | 经物理网卡到 Karing、带核心连接标记的 tcp/4066、UDP 和相关 ICMP → accept | 核心连接没有 socket 的收尾包 |
| 18、19 | 到 `@lan_v4`、`@lan_v6` → accept | 没有 socket 的、发往私网的包（收尾 ACK、RST、ICMP 错误，物理网卡的 RS、NS、MLD） |
| 20 | 其余 → reject | 只计真正的异常 |

`output` 链中 `reject` 规则的计数在正常运行时也可能增长，这些都不是泄漏。2026-11-27 在原机器（当时的 2026-11-14 控制器）上查明：最后一条 `reject`（约每分钟 12 个）主要来自核心关闭到 Karing 的连接后、内核补发的没有 socket 属主的收尾 ACK，少量来自 IPv6 链路控制包；`th dport 53 oifname != "xq-tun"` 那条来自被改送的 TCP DNS 的收尾 ACK（查询本身已得到应答）。2026-11-27 修订用核心连接标记放行核心连接的收尾包、把没有 socket 的 53 端口包也归入 DNS zone、关闭 `xq-tun` 的 IPv6，分别针对这几类，2026-11-28 修订起保留这些。2026-11-28 原机器升级到 2026-11-27 修订后 ON 约 15 分钟内的计数：核心连接的收尾包由核心连接标记的放行规则放出（27 个）；10 次客户端先关闭的 TCP DNS 查询都得到应答，`th dport 53 oifname != "xq-tun"` 保持 0；最后一条 `reject` 只有核心启动时 `xq-tun` 的那 1 个 IPv6 包。`eth0` 保留 IPv6：同日下午虚拟机冷启动之后，它按指数退避（从 4 秒起倍增，最长 3600 秒）发出的路由器请求有 2 个计入了最后一条 `reject`（到 16:32，按计数推断，没有抓包）；内核控制 socket 发出的包没有可用的 socket 属主，`meta skuid` 的规则对它们都不成立。2026-11-28 修订起用第 19 条放行这类发往私网 IPv6 的包（与 OFF 时相同），用第 5 条单独丢弃进入 `xq-tun` 的 IPv6，最后一条 `reject` 只计真正的异常。另外，核心（sing-box）要在客户端关闭 48 秒到 1 分钟以上之后才关闭被接管的 TCP DNS 连接；这无害（没有重传，也没有超时中止），但要观察 53 端口那条规则的计数，查询后至少等 2 分钟。

保持 ON，验证私网直连。`XQ_WIN_HOST` 取默认路由的网关，即 Windows 宿主；`grep` 用 `skuid != ` 匹配，因为核心 UID 因机器而异：

```bash
XQ_WIN_HOST="$(ip -4 route show default | awk '{for (i = 1; i < NF; i++) if ($i == "via") {print $(i + 1); exit}}')"
ip -4 route get 1.1.1.1
ip -4 route get "$XQ_WIN_HOST"
ip -4 route get "$XQ_WIN_HOST" ipproto udp dport 53
sudo nft list chain inet xq_proxy output | grep -F 'skuid != '
ping -c 1 -W 2 "$XQ_WIN_HOST"
sudo nft list chain inet xq_proxy output | grep -F 'skuid != '
```

预期：公网地址 `1.1.1.1` 为 `dev xq-tun table 20260`；Windows 宿主为物理网卡（例如 `dev eth0`），不经表 `20260`；发往它的 53 端口仍为 `dev xq-tun table 20260`（DNS 照样接管）。`grep` 依次列出 `output` 链的第 11、12、13 条：ping 之后第 11 条（`… ip daddr @lan_v4 counter … accept`）的计数应增加，第 13 条（`… counter … reject …`）不应增加。ping 有没有回应取决于 Windows 防火墙，没有回应不算失败。

再验证从 Windows 经 WSL IP 访问 WSL 内的服务。在 WSL 的一个终端启动临时服务（`Ctrl-C` 结束；`--directory` 指向一个空目录，以免把当前目录列给 Windows）：

```bash
python3 -m http.server 8000 --bind 0.0.0.0 --directory "$(mktemp -d)"
```

在另一个终端记下 `output` 链最后一条 `reject` 的计数，WSL IP 见 `xq_proxystatus` 的 `当前 WSL IP：` 一行：

```bash
sudo nft list chain inet xq_proxy output | grep reject | tail -n 1
```

在 **Windows PowerShell** 执行（`<WSL IP>` 换成上面的地址；`localhost:8000` 走 WSL 的 localhost 转发，不能证明这一项）：

```powershell
curl.exe http://<WSL IP>:8000/
```

应返回目录列表的 HTML，之后最后一条 `reject` 的计数不应增加。没有回应时先在 OFF 下做同样的测试：OFF 时也不通，问题在 Windows 一侧。2026-11-27 修订 ON 时这一项会失败（回包按策略路由进入 TUN，按路由推断）。

发往公网的 IPv6 应为 unreachable：当前实现明确阻断公网 IPv6，IPv6 DNS 也不接管（策略规则 18388/18389 让本机发往 53 端口的 IPv6 不可达）；私网 IPv6（`fc00::/7`、`fe80::/10`、`ff00::/8`）对核心以外的 socket 直连。保持 ON，用普通用户运行 UDP 出口诊断：

```bash
python3 "$XQ_WSL_TUN/scripts/xq-proxy/check-udp.py"
```

脚本通过普通 UDP socket 查询公开 STUN 服务，不使用应用代理变量；网络由 TUN 接管。对比它显示的 UDP 公网出口与上面的 HTTPS 出口，确认两者符合所选线路。TCP 和 UDP 可能使用不同出口，不能仅凭地址不同判定泄漏。

UDP 的端到端能力取决于目标 Windows 防火墙、代理节点和 STUN 服务。查询失败只能说明本次所选 STUN 查询未成功；查看 `--help` 可更换服务器复查，不要仅凭 SOCKS 握手成功就判定 UDP 正常。脚本只诊断，不切换开关或修改配置。

关闭并确认恢复：

```bash
xq_proxyoff
xq_proxystatus
cat /etc/resolv.conf
getent ahostsv4 ip.sb
curl --disable -4 --connect-timeout 5 --max-time 15 https://icanhazip.com
```

预期 TUN 核心停止；本功能的 DNS 接管规则、DNS 连接映射和 DNS zone 中本功能留下的其他连接、自有策略规则、表 `20260` 中的自有路由（TUN 路由、黑洞和 IPv6 unreachable）以及 guard 被移除，每一类删除后控制器都重新列出核对；保留优先级或表 `20260` 中不属于本功能的规则和路由原样保留。`/etc/resolv.conf` 没有被改动，查询直接回到 WSL/Windows DNS，普通网络可用。`xq_proxyoff` 关闭成功后最后打印 `直连出口 IP：…`；两个查询站点都不可达时改在 stderr 打印 `直连出口 IP：获取失败，代理已关闭；原网络可能不通，或这两个查询站点直连不可达。`，仍返回 0（2026-11-27 修订的函数这时返回 1）。状态显示 `代理状态：已关闭（恢复原网络）` 并返回 0，不再显示 DNS 行，也不做 DNS 探测；`sudo journalctl -t xq-proxyctl -n 5 --no-pager` 中有 `off completed: owned DNS mappings, routes and guard removed (…); controller 51cacb56db50`（末尾是控制器 sha256 的前 12 位，当前修订 F 为 `2286fa54b7c1`，修订 E 为 `b326a0d8d087`，修订 D 为 `51cacb56db50`，修订 C 为 `072373a8e6c1`，修订 B 为 `a77a5d894e08`，2026-12-04 修订 A 为 `6b45c3c2b2e1`，2026-11-28 修订为 `a744affb0ad6`，见第 9 节）。`ip link show xq-tun` 此时应报设备不存在，这是期望结果；`sudo nft list table inet xq_proxy` 应报表不存在，`ss -H -l -n -t -u sport = :40` 应无输出，`ip -4 rule show` 中没有 18388–18395 和 18400–18402，`ip -6 rule show` 中没有 18388–18392 和 18402，`ip -4 route show table 20260` 不再列出路由，核心的启动记录 `/run/xq-proxyctl/core.json` 已删除。

如果 conntrack zone `20262` 中有不属于本功能的连接，OFF 照常完成，控制器返回 0，但状态显示 `OFF，但开启会被拒绝`，并在最后打印 `警告：关闭已完成；上面列出的 DNS conntrack zone 问题不影响现在的网络，但下一次 xq_proxyon 会因此拒绝启用`；处理办法见第 10 节。

## 9. 必做的完整重启验收

在目标 WSL 中手动 ON，然后保存工作，并记下 WSL 虚拟机这次启动的标识（内核的 `boot_id`）：

```bash
cat /proc/sys/kernel/random/boot_id
```

在 **Windows PowerShell** 中先看有哪些发行版在运行，再停止整个发行版：

```powershell
wsl --list --verbose
wsl --terminate Ubuntu
```

发行版停止时 systemd 只停止核心，不执行 OFF。列表中还有别的发行版为 `Running` 时，WSL 虚拟机和各发行版共享的网络命名空间会继续运行：按规则推断，目标发行版停止期间，它 ON 时留下的防直连规则和黑洞路由会让其他发行版的网络失败关闭（2026-11-28 修订起私网地址仍直连），直到目标发行版再次启动、由启动复位删除它们（未实测）。这种情况下，停止后应尽快重新打开目标发行版。

再次打开该发行版，不执行 ON：

```bash
cat /proc/sys/kernel/random/boot_id
xq_proxystatus
getent ahostsv4 ip.sb
curl --disable -4 --connect-timeout 5 --max-time 15 https://icanhazip.com
sudo journalctl -b -t xq-proxyctl --no-pager
sha256sum /usr/local/sbin/xq-proxyctl
```

预期默认 OFF（`代理状态：已关闭（恢复原网络）`，返回 0）且普通联网可用；本次启动的 `xq-proxyctl` 日志包含 `boot-off completed: owned DNS mappings, routes and guard removed (…); controller <控制器 sha256 的前 12 位>`。ON、OFF 和 boot-off 的完成事件都以 `controller <控制器 sha256 的前 12 位>` 结尾，用来确认记录来自哪一版控制器：这里应等于上面 `sha256sum` 输出的前 12 位（也可用免密码的 `xq_proxystatus --fingerprint` 直接查看），本目录当前的修订 F 为 `2286fa54b7c1`（修订 E 为 `b326a0d8d087`，修订 D 为 `51cacb56db50`，修订 C 为 `072373a8e6c1`，修订 B 为 `a77a5d894e08`，修订 A 为 `6b45c3c2b2e1`，2026-11-28 修订为 `a744affb0ad6`，2026-11-27 修订为 `13d565953691`）。

`wsl --terminate` 只停止发行版，不一定重启 WSL 虚拟机，没有别的发行版在运行时也可能如此。前后两次 `boot_id` 相同就说明虚拟机没有重启（2026-11-27 修订的第 7 节隔离测试可能留下的 `dummy0` 也还在）：ON 时的防直连规则表、策略路由、表 `20260` 的黑洞路由和 DNS 映射在发行版停止期间一直留在内核里，由这次启动的启动复位删除；`journalctl -b` 列出的是虚拟机这次启动以来的全部记录，还有 terminate 之前的 ON、OFF 和更早的 `boot-off completed`，只认带上述控制器后缀、时间在这次重新打开之后的那一条。`boot_id` 变了就说明虚拟机也重启了：内核里没有残留，启动复位只删除磁盘上的 ON 标记，`-b` 也只有这次启动的记录。两种情形的预期结果相同；要让虚拟机一起重启，可改用 `wsl --shutdown`（会同时停止全部发行版）。

启动复位只在 systemd 仍在启动过程中（`SystemState` 为 `initializing` 或 `starting`）执行。系统已经运行后 `xq-proxy-boot.service` 再被启动（例如 `systemctl restart xq-proxy-boot.service`，或单元已停止时 `isolate`、`systemctl default` 再次启动 `multi-user.target`）时，它不改动任何配置，日志记录 WARNING `boot-off refused: systemd SystemState is <状态>, not starting up; nothing changed`，单元以失败结束，提示改用 `xq_proxyoff`；读不到 `SystemState` 时照常复位。因此不能用重启这个单元代替 OFF 或完整重启。OFF 也不再停止这个单元。

再手动 ON，新开第二个终端，状态应仍为 ON；新终端不能自动关闭代理。在第二个终端也运行 `xq_proxystatus` 和 `getent ahostsv4 ip.sb`：WSL 新会话可能重建 `/etc/resolv.conf`，但 DNS 接管在 nftables 中完成，状态应仍返回 0，解析应成功。

这里只关闭终端窗口并不能证明 WSL 已完整停止。新机器必须执行这一节，不能省略。原机器的记录：

- 2026-11-14 控制器期间有三次完整启动（2026-11-15 06:21、2026-11-27 16:10 和 19:58，此前都是正常关机，都是虚拟机冷启动）：每次 `xq-proxy-boot.service` 都在用户会话之前完成 `boot-off`，之后由用户手动 ON，日志为 `on completed: configuration and default DNS healthy`；但没有记录本节的 OFF 联网检查和第二终端检查，不算本节验收。
- 2026-11-28 升级到 2026-11-27 修订后，按本节完成验收（即那次 `upgrade.py` 打印的第 5 步）。ON 后在 PowerShell 列出发行版，只有 Ubuntu 在运行；`wsl --terminate Ubuntu` 前后 `boot_id` 相同、`dummy0` 仍在，即虚拟机没有重启；由此推断 ON 时的规则和路由在发行版停止期间留在了内核里（停止期间无法列出）。03:18:47 启动复位记录 `boot-off completed: owned DNS mappings, routes and guard removed; controller 13d565953691`，`xq-proxy-boot.service` 为 `active (exited)`、`Result=success`（启动门槛放行）；重新进入后 `xq_proxystatus` 为 OFF、返回 0，`getent`、`curl` 和 `sha256sum` 符合预期；`-b` 另外列出了 2026-11-27 19:58:40 旧控制器写的、不带后缀的 `boot-off completed`。这是 2026-11-27 修订的 `boot-off` 第一次在宿主上运行，按上面的推断走的是内核里有 ON 残留的那条路径（完成日志不论有没有残留都是同一句）。随后 ON（03:19:53）、OFF（03:20:03），`systemctl is-active xq-proxy-boot.service` 仍为 `active`：新版 OFF 确实不再停止这个单元。
- 第二终端检查不是用户做的：用户重启后再次 ON（03:20:14）之后，由 Claude（Claude Code 会话）在 03:23 新开交互式 bash（`bash -ic`，像新终端一样加载 `~/.bashrc` 和 `proxy.bash`）复现：`xq_proxy*` 函数已加载，没有 `*_proxy` 环境变量，`getent ahostsv4 ip.sb` 解析成功；之后只读的 `xq-proxyctl status` 仍为 ON、健康、返回 0，核心 PID 不变。这不等于从 Windows 新开一个 WSL 终端。
- 冷启动：2026-11-28 16:26:32 和 16:27:09 原机器（2026-11-27 修订）的虚拟机冷启动了两次。第一次启动时 ON 标记仍在（内核里没有残留，只有磁盘上的 ON 标记，是更简单的一种），两次 `boot-off` 都正常完成；16:28:21 用户再次 ON，之后状态健康、返回 0。冷启动之后 `eth0` 按退避发出的路由器请求在 2026-11-27 修订下计入 `output` 链最后一条 `reject`（不是泄漏），2026-11-28 修订起第 19 条放行它们（第 8 节）。见[部署记录](WSL-全流量代理部署记录.md)的“2026-11-28 下午：冷启动观察与 Gemini 审查”。
- 2026-11-29 升级到 2026-11-28 修订后（那次 `upgrade.py` 打印的第 6 步）：从干净的 OFF 再次 ON 之后，在 ON 状态下重启；这次是虚拟机冷启动（`uptime -s` 为 00:44:42，`dummy0` 不在了）。本次启动的日志只有 00:44:37 的 `boot-off completed: owned DNS mappings, routes and guard removed; controller a744affb0ad6`（刚启动时日志的时间可能比 `uptime -s` 早几秒）和随后的 OFF 状态输出，重新进入后 `xq_proxystatus` 为 OFF：ON 标记仍在时的冷启动在 2026-11-28 修订的控制器下也观察到了。之后 ON（00:45:52 完成）健康，冷启动之后 `eth0` 的 1 个路由器请求由第 19 条放行，最后一条 `reject` 为 0（第 8 节）。`boot_id` 没有记下（内核启动时间说明虚拟机重启了），本节的 OFF 联网检查（`getent`、直连的 `curl`）和第二终端检查没有做；重启之前 OFF 的直连出口查询成功。见[部署记录](WSL-全流量代理部署记录.md)的“2026-11-29 部署与验收”。
- 2026-12-04 升级到 2026-12-04 修订 A 后：保持健康 ON 状态在 Windows 侧执行 `wsl --shutdown` 冷启动（`boot_id` 由 `9bbe54eb…` 变为 `55dd5061…`），17:58:36 新版 `boot-off` 完成（`boot-off completed: owned DNS mappings, routes and guard removed (0 rules, 0 routes, guard table absent, core not running); controller 6b45c3c2b2e1`；冷启动时内核本来为空，计数为 0 属预期）；进入后 `xq_proxystatus` 显示 `已关闭（恢复原网络）`，随后 `xq_proxyon` 与 `tests/host-accept.py --expect on` 21 项全 PASS。本次冷启动后、手动 ON 之前的 OFF 直连 DNS/HTTPS 与第二终端检查未当次记录，留待下一次计划中的 Windows 侧重启一并补录。（2026-12-09 注：16:01 修订 C 的冷启动后补做了这两项，见第 12 节与部署记录；19:09 修订 D 的冷启动后 `boot-off`（`controller 51cacb56db50`）复位为 OFF，这两项没有再做。）
- 2026-12-10 升级到修订 F 后：保持健康 ON 重启发行版，内核没有重启（`boot_id` 不变），15:52:53 修订 F 的 `boot-off` 记 `boot-off completed: owned DNS mappings, routes and guard removed (17 rules, 2 routes, guard table deleted, core not running); controller 2286fa54b7c1`：核心已由关机流程停止，ON 留在内核中的规则、路由和防直连表由它删除；随后虚拟机冷启动（新 `boot_id`），这时开关已是 OFF，`boot-off` 计数为 0。重新进入后 `xq_proxystatus` 为 OFF，再 ON 健康、`host-accept.py --expect on` 22 条 PASS；重启后首次 ON 前的 OFF 联网检查和第二终端检查没有做（OFF 联网检查在 16:50 修订 F 的 OFF 之后做了，正常）。见[部署记录](WSL-全流量代理部署记录.md)的“2026-12-10 修订（修订 F）与验收”。
- `/etc/resolv.conf`：ON 期间 WSL 实际重建过三次链接（2026-11-27 16:22:59、20:41:19 和 2026-11-28 02:17:57，都在 2026-11-14 控制器下，都仍指向 `/mnt/wsl/resolv.conf`），第一次之后 16:23:40 的状态检查仍然健康；发行版启动时也会重建（2026-11-28 03:18:57）。

## 10. 故障定位与恢复

```bash
xq_proxystatus
sudo journalctl -u xq-proxy.service -n 80 --no-pager
sudo journalctl -u xq-proxy-boot.service -n 40 --no-pager
sudo journalctl -t xq-proxyctl -n 80 --no-pager
```

`xq-proxyctl` 标签记录控制器的启停结果、默认 DNS 探测失败和控制器报错；ON、OFF 和 boot-off 的完成事件末尾带 `controller <控制器 sha256 的前 12 位>`。核心的连接错误仍看 `xq-proxy.service`。普通用户不带 sudo 直接运行 `/usr/local/sbin/xq-proxyctl` 时，只打印一行 `xq-proxy: 需要 root 权限：请用 sudo 执行（…），或在 Bash 中使用 xq_proxyon、xq_proxyoff、xq_proxystatus` 并返回 1，不读状态，也不写日志。

- `ON，但配置异常`：按每行 `检查异常：` 的具体项目检查，例如核心、本地 DNS TCP/UDP 40 监听（或 `DNS 入口端口 40 上有不属于代理核心的监听：…`）、接管规则摘要、表 `20260` 的 TUN 路由和 `IPv4 黑洞回退路由缺失`、`自有 TUN 的 IPv6 未关闭`、物理网卡的严格反向路径过滤（`rp_filter=1` 会丢弃 Karing 的回包，控制器只报告、不修改；2026-11-28 修订起只在 Windows 宿主不在私网范围时报告，在范围内时 Karing 的回包按私网规则通过反向路径检查）、`IPv4 私网直连路由规则（<范围>）缺失或不匹配` 之类的策略规则问题。手动 `xq_proxyon` 重新应用；核心健康时不重启，已有连接不中断，只有核心未运行、上游/网卡/代理用户变化、TUN 不符、入口监听不完整、配置或核心二进制变化，或核心的启动记录不符（见下面的启动记录一条）时才重启核心，重启前先 `systemctl reset-failed`，不会被此前失败触发的启动次数限制挡住。
- `检查异常：开启尚未完成（上一次 xq_proxyon 中断、失败或被拒绝）：…`：上一次 ON 没有走完，可能是核心没有启动完成或还没附加路由、防直连规则丢失后的修复没有完成，或规则停在只阻断形态。只阻断形态下 `DNS 接管：暂停（防直连规则停在只阻断形态，新 DNS 被拒绝，不是直连）`，其余流量除私网地址外只能经 TUN 走代理，否则被拒绝。按同一行的提示，处理好原因后执行 `xq_proxyon` 继续，或执行 `xq_proxyoff` 关闭。
- `检查异常：上一次 xq_proxyon 没有完成；核心随后已启动并附加路由（systemd 自动重启，或该次开启在确认后被中断）。请执行 xq_proxyon 完成开启`：一次 ON 失败或被中断之后，systemd 自动重启了核心（或那次 ON 在 `attach` 确认之后被中断），核心已附加路由，但开启没有完成。执行一次 `xq_proxyon` 即可。2026-11-27 修订下，自动重启时的 `attach` 会把那次 ON 直接记为完成；2026-11-28 修订起只有 `xq_proxyon` 本身能完成开启。
- 核心的启动记录：`prepare` 在核心每次启动之前把这次启动（systemd 的 `$INVOCATION_ID`）和配置、二进制的摘要写到 `/run/xq-proxyctl/core.json`，`attach` 核对之后才附加路由并确认记录。状态报 `没有本次核心启动的加载记录（核心不是由当前版本的服务单元启动的）`、`核心的这次启动没有完成确认`、`当前核心尚未加载最新配置` 或 `代理核心二进制已变化，需要重启加载` 时，执行 `xq_proxyon`，它会重启核心。核心启动失败、`xq-proxy.service` 日志中 `attach` 报 `核心启动期间配置或二进制被修改，或核心不是由本版本服务单元启动；guard 保留，拒绝附加路由` 时，防直连规则保留；确认没有人在这期间改 `/etc/xq-proxy/sing-box.json` 或 sing-box 二进制，再执行 `xq_proxyon`。`xq_proxyon` 报 `systemctl restart xq-proxy.service 已返回，但…；guard 保留` 时，重启之后没有被 `attach` 确认的启动记录（例如单元的启动条件不满足，systemd 没有真的启动核心）：看 `xq-proxy.service` 的日志，处理后再执行 `xq_proxyon`，或执行 `xq_proxyoff`。
- `xq-proxy.service 没有以特权（+）执行的 ExecStartPre=+/usr/local/sbin/xq-proxyctl prepare`（`ExecStartPost=+/usr/local/sbin/xq-proxyctl attach` 同样）或 `xq-proxy.service 的单元文件已改动、尚未重新载入（NeedDaemonReload=…）`，以 `请安装本版本的服务单元并执行 systemctl daemon-reload` 结尾：systemd 加载的核心单元不是本版本，或单元文件改动后还没有 daemon-reload；从 OFF 开启和重复 ON 都会拒绝。用 `systemctl show xq-proxy.service --property=ExecStartPreEx,ExecStartPostEx,NeedDaemonReload` 核对（预期见第 12 节），已有安装按第 12 节用 `upgrade.py` 安装本版本单元。控制器靠 systemd 的 `Exec*Ex` 属性看命令前的 `+`：Ubuntu 24.04 的 systemd 255 有这些属性；没有它们的 systemd 上，这一项总是报告缺失，ON 会被拒绝。
- `检查异常：已加载的防直连规则不是本版本控制器生成的规则（升级后尚未重新加载）；防直连仍然有效，请执行 xq_proxyon 重新加载`：只在 ON 期间替换了控制器（没有按第 12 节先 OFF）时出现。执行一次 `xq_proxyon` 就地重载规则，核心健康时不重启。修订 F 起不支持在 ON 状态下替换 2026-11-27 及更早的控制器：旧形态的 `18402` 会让 ON 被拒绝（`策略路由优先级 18402（-4）已有不属于本功能或被改动的规则；guard 保留，拒绝覆盖`，先 OFF、确认是旧规则后手工删除，见下面 `Reserved policy routing priority` 一条），指向旧入口 1053 的映射也不再迁移。
- `net.ipv4.ip_unprivileged_port_start 为 N：普通用户可以绑定 DNS 入口 127.0.0.1:40…` 或 `xq-proxy.service 的 … 没有 CAP_NET_BIND_SERVICE：代理核心无法监听 DNS 入口 127.0.0.1:40…`：前者把该值恢复为大于 40 的值（内核默认 1024；为无 root 容器等设为 40 及以下的系统不能再从 OFF 开启），后者说明 systemd 加载的核心单元不是本版本，安装本版本单元并执行 `sudo systemctl daemon-reload`（已有安装用第 12 节的 `upgrade.py`）。从 OFF 开启时两者都会拒绝；已经 ON 时端口门槛被降低只由状态报告，不拒绝重复 ON，以免重启后的核心拿不回自己的入口。
- `配置完整，但默认 DNS 探测失败`：规则和路由完整，但向默认 resolver 发出的探测查询（经本地入口和 Karing 的 DoH，最多 4 秒）没有得到成功答案。先检查 Karing 节点和全代理端口，再看 `xq-proxy.service` 日志；此时状态返回 1，`xq_proxyon` 不显示公网出口。修订 E 起，状态随后以 `xq-proxy` 身份绕过核心、经 Karing 再发一次同样的 DoH 查询（同样最多 4 秒）并给出 `判断：`：指向 Karing 或节点时先处理 Karing；上游正常而默认 DNS 复测仍失败、核心是同一进程时，判断故障在 WSL 内的核心或它的 DNS 接管，按提示执行 `sudo systemctl restart xq-proxy.service`（防直连规则保持，重启期间断网而不直连），再执行 `xq_proxystatus` 复查（`xq_proxyon` 不会重启仍在运行的核心）；复测成功说明只是一时变慢。`sudo xq-proxyctl status --upstream` 可随时单独探测上游。
- 代理不可用：保持 ON 时，防直连规则会阻止回落，DNS 也不会回落到 WSL 原 DNS；需要普通网络时明确执行 OFF。
- OFF 时执行 `xq_proxyon` 被拒绝，报错以 `；未改变网络` 结尾：这是从干净的 OFF 开启时的预检，网络、ON 标记和状态都没有改动，不需要执行 OFF。按报错原因处理：`Karing <网关>:4066 SOCKS5 握手失败` 检查 Karing 是否运行、全代理端口和共享设置；`默认 resolver 缺少 IPv4 DNS` 或 `DNS 配置不可读取` 先恢复 OFF 下可用的 `/etc/resolv.conf`；`代理核心配置未通过 sing-box check` 核对 sing-box 是否为第 6 节安装的 1.14.4；`DNS 端口 40 已被其他进程占用，拒绝启用：…` 按其中列出的进程和 UID 找出占用者；端口门槛和单元能力见上面 `net.ipv4.ip_unprivileged_port_start …` 一条，`prepare`、`attach` 和 `NeedDaemonReload` 见上面单元一条。
- 任何命令报 `xq-proxy: 当前不在宿主（PID 1）的网络命名空间中：这里的规则和路由不是开关和记录所描述的；拒绝执行`（或 `PID 1 不是 systemd（看到的不是本发行版的系统）；拒绝执行`）并返回 1，journal 记 WARNING `controller refused: …`：控制器是在 `unshare --net`、容器等别的网络命名空间里运行的，什么都没有读或改。在发行版自己的终端执行。
- `上一次 xq_proxyoff 没有完成：本功能的策略路由（…）…还在；请先执行 xq_proxyoff，再执行 xq_proxyon`：OFF 中途停止，留下了本功能自己的规则或表 `20260` 中的路由，并另有一行提示 `上一次关闭没有完成，本功能的残留配置仍在：…`。先执行 `xq_proxyoff` 完成清理，状态回到 `已关闭（恢复原网络）` 后再开启。只有不属于本功能的对象占用控制器保留的优先级（IPv4 18388–18395、18400–18402，IPv6 18388–18392、18402）或表 `20260` 时，才报 `Reserved policy routing priority is already in use (-4: <优先级>; reserved: 18388–18395, 18400–18402)`（IPv6 为 `-6` 和它的保留范围）或 `Reserved routing table is already in use`：找出它们的使用者（`ip -4 rule show`、`ip -6 rule show`），把它们移到别的优先级，不要删除它们来强行开启。例外：修订 F 起，优先级 `18402` 上不带 `iif lo` 的 `from all lookup 20260` 是 2026-11-27 及更早的控制器留下的旧规则（只会在 ON 状态下手工替换了控制器时出现），删除时先 `xq_proxyoff`（OFF 删掉本功能自己的 `18402`，保留旧规则），再用 `ip -4 rule show pref 18402`、`ip -6 rule show pref 18402` 确认剩下的是不带 `iif lo` 的旧规则，然后执行 `sudo ip -4 rule del pref 18402 lookup 20260`、`sudo ip -6 rule del pref 18402 lookup 20260`。这两条命令不区分有没有 `iif lo`：ON 时执行，删掉的可能是本功能现在的规则（带 `iif lo`），本机发往公网的流量随即被防直连规则拒绝（不会直连），要再执行 `xq_proxyon` 补回。
- 已经是 ON 时执行 `xq_proxyon`，Karing 不可用：顺序仍是先装回防直连规则再握手，报 `Karing <网关>:4066 SOCKS5 握手失败：…`，并提示 `未自动回退直连。恢复原网络请执行 sudo xq-proxyctl off。`。防直连规则和 ON 标记保留，不会因为这次失败而撤除；Karing 恢复后再执行 `xq_proxyon`，或执行 OFF 回到普通网络。
- WSL 改写或重建 `/etc/resolv.conf` 不再影响 ON：控制器不写这个文件，也不把 WSL 默认 resolver 报告为异常。原机器 2026-11-14 的断网，正是旧控制器在 resolver 被改回 WSL 默认值后拒绝该 DNS 所致。只有 resolver 没有 IPv4 DNS 时才报告（修订 E 及以前还报告残留的旧版 TUN resolver，即 `172.30.255.2` 或旧管理标记，并在下一次 `xq_proxyon` 时迁移回原 DNS；修订 F 起按普通 resolver 对待，`install.py` 和 `upgrade.py` 仍拒绝它，手工遇到时先把 `/etc/resolv.conf` 恢复成 WSL 的链接）。resolver 按 glibc 的读法判断：glibc 只用前 3 个 nameserver，它们都是被阻断的 IPv6、IPv4 排在第 4 个以后时报 `默认 resolver 缺少 IPv4 DNS：glibc 只使用前 3 个 nameserver…`；IPv6 排在 IPv4 之前、启用了 `options rotate` 或超过 3 个 nameserver 时只有 `提示：` 行，不算异常。
- ON 被拒绝，并提示 conntrack、DNS 端口 40 或 conntrack zone/mark：这些检查都在改动网络之前。缺少 conntrack 时按第 4 节安装；端口、zone 或 mark 被其他程序使用时，先找出使用者，不要删除它们来强行开启。
- 报错 `原 DNS 备份无效，且无法核实 WSL 原 DNS；保留保护规则，拒绝误恢复 TUN DNS`（修订 F 起不再出现）：修订 E 及以前的控制器只会在 `/etc/resolv.conf` 仍是旧版 TUN resolver（`172.30.255.2` 或旧管理标记）、而保存的原 DNS 和 `/mnt/wsl/resolv.conf` 都无法核实时出现，此时控制器不恢复错误的 DNS，防直连规则保留。先手动把 `/etc/resolv.conf` 改成 OFF 下实际可用的 DNS 配置（不含 `172.30.255.2` 和旧管理标记），再执行 ON 或 OFF。resolver 不是旧版残留时，旧备份失效不影响 ON、OFF 和启动复位，状态也不报告它。
- `xq_proxystatus` 报告 `防直连：缺失`、`DNS 接管：无（防直连规则表缺失，DNS 可能正在直连）` 和 `检查异常：防直连规则表缺失`：`inet xq_proxy` 表被删除，原因可能是有人执行了 `nft flush ruleset`，或启动、重载、重启、停止了会清空规则集的 `nftables.service`（Ubuntu 默认的 `/etc/nftables.conf` 含 `flush ruleset`）。此时 DNS 改写已经消失：发往 WSL 本地 resolver（如 `10.255.255.254`，`lo` 上的本机地址）的查询直达 WSL/Windows 的 DNS 路径；发往其他地址 53 端口的查询由策略规则 18388/18389 留在 TUN（由核心回答）或表 `20260` 的黑洞（核心不在时报 `EINVAL`），不会直连局域网的 resolver，IPv6 DNS 不可达；私网地址与 ON 时一样直连；绑定物理网卡的程序可以借内核的 on-link 回退越过黑洞，直达同网段的主机；其余 IPv4 在核心存活期间仍进入 TUN，核心停止后落入黑洞路由，不再直连。控制器报错时的恢复提示也会如实说明 `防直连规则表缺失：DNS 和绑定物理网卡的程序可能正在直连…`。执行 `xq_proxyon`：它先装回只阻断的防直连规则并记录下来（`phase=repairing`），再做可能拒绝的检查。检查被拒绝时报告 `开启尚未完成（…）：<原因>。防直连规则停在只阻断形态：新 DNS 被拒绝，不是直连…`；检查通过后完整规则装回，之后的步骤（如 Karing 握手）再失败时，状态显示 `开启尚未完成（…）：防直连规则曾丢失，这次修复没有完成…`。处理好原因后再执行 `xq_proxyon`，也可以执行 OFF。没有定时检查，清空后不会自动发现；说明这些后果不等于清空是安全的，ON 期间不要做这些操作。详见 [配套脚本说明](scripts/xq-proxy/README.md) 的“nftables 规则集被整体清空”和“已知限制”。
- OFF 中途报错：状态显示 `OFF，但存在残留配置`，其中策略规则、路由和 DNS 映射的残留带计数（例如 `OFF 状态仍有 3 条 -4 策略路由残留`），防直连规则可能仍在。排除报错原因后再次执行 OFF，会继续清理本功能资源；OFF 只删本功能自己的对象，删除后重新列出核对，删不掉就保留防直连规则并报错。ON 期间不要卸载 conntrack；OFF 需要它清理本功能的 DNS 映射。
- `OFF，但开启会被拒绝`：本功能没有残留，但 conntrack zone `20262` 中有不属于本功能的连接（`检查异常：DNS conntrack zone 20262 存在不属于本功能的连接（N 条）…`）。它们不影响当前网络，但 `xq_proxyon` 会拒绝开启，任何版本的 `xq_proxyoff` 都不会删除它们。用 `sudo conntrack -L -f ipv4 --zone 20262` 查明是哪个程序在用这个 zone，等它不再使用、这些连接过期后再开启。
- `另一个 xq-proxyctl 正在执行：等待 60 秒后仍未拿到控制锁 /run/xq-proxyctl/lock；请等它结束后重试`：on、off、status、check 和 boot-off 同一时间只运行一个，最多等 60 秒，不会无限挂起；这次什么都没改。修订 E 的 `check` 不等，锁被占用时立即以 4 跳过。控制锁目录 `/run/xq-proxyctl` 必须是 root 专用目录，不符合时控制器拒绝执行并说明。
- `xq-proxy-boot.service` 失败，日志为 `boot-off refused: systemd SystemState is …, not starting up; nothing changed`：系统已运行时有人再次启动了这个单元，开关保持原样，见第 9 节；要关闭代理执行 `xq_proxyoff`。
- 脚本或定时任务判断状态用 `sudo xq-proxyctl check`（修订 E）：退出码 0 为 ON 且健康，1 为有问题但防直连规则已核实、不会直连，2 为无法确认没有直连（规则缺失、被改动、无法核实，或检查本身没有完成，按 `检查结果：2（…）` 一行处理：由判定得出时其后有 `处理：`，检查没有完成时只有这一行，原因在括号内），3 为 OFF（按设计直连），4 为另一个控制器正在执行而跳过；读不到 `检查结果：` 一行时按 2 处理。详见[配套脚本说明的“2026-12-10 修订 E”](scripts/xq-proxy/README.md#2026-12-10-修订-e)。
- 不用 `ping` 单独证明远端连接或代理出口；以 DNS、HTTPS 服务端出口、路由和 UDP 实测为准。

即使函数没有加载，恢复入口仍可直接调用：

```bash
sudo /usr/local/sbin/xq-proxyctl off
```

不要清空全机 nftables 规则、conntrack 表或删除所有策略路由。若需撤销安装，先 OFF，再根据安装清单只移除本方案文件、`.bashrc` 加载段及专用用户；不要恢复旧机器的状态文件。

其余已知限制见 [配套脚本说明](scripts/xq-proxy/README.md) 的“已知限制”，其中与日常使用直接相关的有：ON 时私网地址直连，WSL 中核心以外的每个 UID 都能访问 Windows 宿主、局域网和容器的任何端口，包括 Karing 的其他入站端口和 Windows 上其他的代理、VPN 或 DNS 服务（收紧办法见第 2 节）；Docker 等其他网络命名空间按设计不接管，容器自己设置代理，而无 root 的容器引擎（RootlessKit、slirp4netns、pasta）、Podman 的 aardvark-dns 向上游的查询、`--network host` 的容器、使用宿主网络的 BuildKit 和 dockerd 自己拉镜像都从 WSL 的网络命名空间发出，和普通进程一样被接管；核心 UID 在整个虚拟机网络命名空间里都被当作核心，以这个 UID 运行的 `--network host` 容器（postgres、redis、mongo 的镜像常用 999）或其他发行版的进程只能到达 Karing（失败关闭）；网桥和其他命名空间的网段必须在私网范围内（Docker 的默认地址池在范围内），否则与它们之间的流量进入 TUN，状态给出 `提示：`；只接管 53 端口的 DNS，mDNS、LLMNR、NetBIOS 和发往局域网的 DoT/DoH 直连；从源端口 53 连接本机的对端得不到回包；Windows 网关在 ON 期间变化只在状态中报告，需要再次 `xq_proxyon`；有人清空 conntrack 表（`conntrack -F`）后，核心已有连接失去核心连接标记，之后它们的收尾包被拒绝（失败关闭）；iptables-legacy 或 `xt` 形式的外来规则若把别人的 DNS 流放进 zone `20262`，OFF 和干净的 ON 会删掉这些条目（nft 规则集里看得到的外来 zone/mark 用法仍会让 ON 拒绝开启）。

## 11. 可选：Codex、Claude Code 和 MCP

基础 WSL/TUN 验收完成后，按 [开发工具配置](WSL-开发工具配置.md) 安装 Linux 版工具、登录自己的账号和配置 MCP。旧机器的现成 fnm、Node、uvx 不会因为复制 Wiki 自动出现在新机器上。

现有 [操作记录](2026-11-13-操作记录.md)、[部署记录](WSL-全流量代理部署记录.md) 保留了诊断过程。旧的环境变量版代理函数仅供历史参考，不要叠加到新 TUN 开关上。

## 12. 已经运行本方案的机器：用 upgrade.py 升级

本节只适用于已经按本方案安装过、要换成本目录当前修订的 WSL（原机器 2026-11-28 从 2026-11-14 控制器升级到 2026-11-27 修订、2026-11-29 再升级到 2026-11-28 修订、2026-12-11 从它直接升级到修订 F；`workpcchris` 2026-12-04 起依次升级到修订 A、B、C、D、F；经过见本节末尾），新机器按第 1–11 节操作。不要在这样的机器上再次运行 `install.py`：它只做首次安装，发现已有控制器、单元、`proxy.bash`、运行期标记或控制锁就拒绝（`Fresh installation only; existing files must be reviewed manually: …`）。`upgrade.py` 只管理下面四个已安装文件，原地替换其中有变化的；`xq-proxy` 账号、`.bashrc` 加载段和状态文件保持不变：

| 源文件 | 安装位置 | 当前 2026-12-10 修订 F（`workpcchris` 和原机器已部署） |
| --- | --- | --- |
| `xq-proxyctl` | `/usr/local/sbin/xq-proxyctl`（0755 root:root） | `2286fa54…`，替换（修订 E 为 `b326a0d8…`，修订 D 为 `51cacb56…`，修订 C 为 `072373a8…`，修订 B 为 `a77a5d89…`，修订 A 为 `6b45c3c2…`，2026-11-28 修订为 `a744affb…`） |
| `xq-proxy.service` | `/etc/systemd/system/xq-proxy.service`（0644 root:root） | `db2771ef…`，与修订 D 相同（核心从标准输入读配置；从修订 A 至 C 升级时替换，需要 `daemon-reload`；修订 A 至 C 为 `a8eeb9fe…`，`Restart=always` 加指数退避 `2s→60s`） |
| `xq-proxy-boot.service` | `/etc/systemd/system/xq-proxy-boot.service`（0644 root:root） | `5c71563b…`，2026-11-14 以来没有变 |
| `proxy.bash` | `~/.config/xq/proxy.bash`（0644，归目标账号） | `1a42807a…`，与 2026-12-05 修订 B 相同（`xq_proxystatus` 支持 `--local`/`--quick`/`--fingerprint`；2026-12-04 修订 A 为 `d20218c9…`） |

已安装的每个文件必须与本目录版本相同，或是 `upgrade.py` 中登记的发布版（`RELEASES`）；其他内容视为本地修改，拒绝覆盖，并给出 `diff -u` 核对命令。源文件（包括不被安装、但其检查会用在新版本上的 `install.py`）必须与 `WSL_TUN/SHA256SUMS` 一致。

下面的 OFF、`--install`、`--rollback`、ON 和完整重启都会改动这台 WSL：由使用者在自己的终端执行，不要在依赖本机网络的会话（例如经本机 TUN 联网的 Codex、Claude Code 会话）里执行；OFF 期间经代理的连接会断开。`upgrade.py` 不拿控制器的锁，运行期间不要切换代理。

先把本仓库更新到包含要部署的修订的版本，按第 1 节设置 `XQ_WSL_TUN`，在 `WSL_TUN` 目录执行 `sha256sum -c SHA256SUMS`，应全部为 `OK`。然后关闭代理并确认是干净的 OFF（改动网络）：

```bash
xq_proxyoff
xq_proxystatus
```

状态应为 `代理状态：已关闭（恢复原网络）`，返回 0，没有 `检查异常：` 行。再做只读检查，查看升级计划：

```bash
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --check
```

`--check` 不改任何东西。它列出每个已安装文件的处理（`替换`、`不变`、`重装`、`拒绝`）和是否需要 `daemon-reload`：单元内容不变、只改权限或属主时也要（`systemd：… 内容不变、只改权限或属主，写入后仍执行 systemctl daemon-reload（systemd 按单元文件的修改时间判断它是否改动）`）。它独立于任何版本的控制器核对干净的 OFF：没有 ON 标记、运行中的核心、`inet xq_proxy` 表、IPv4 18400–18402 和 IPv6 18402 的策略规则、本功能在 18388–18395 的规则、表 `20260` 中的路由、`xq-tun`、zone `20262` 中的连接和旧版 TUN DNS；IPv6 18400、18401 上的规则不算本功能的残留（任何修订都没有在那里加过 IPv6 规则）。它还核对 sing-box 1.14.4、`xq-proxy` 账号、两个单元（没有 drop-in、启动复位已启用、核心单元不自启）和宿主网络命名空间；并按 `install.py` 的逻辑检查新版本自己的前提：新的核心单元带三项能力、各只有一行以 root 执行的 `prepare` 和 `attach`，端口门槛大于 40、端口 40 空闲、绝对路径工具齐全、`nft --check` 能载入新规则、临时命名空间里能加上新的策略规则和常驻路由，新版本才保留的优先级（IPv4 18388–18395，IPv6 18388–18392）上没有别人的规则。通过时最后一行为 `检查通过，未改动任何东西。执行升级：sudo python3 -I …/upgrade.py --install`。

被拒绝时，计划之后是 `不能升级（未改动任何东西）：` 和逐条原因，退出码为 1。常见的有：代理仍为 ON（输出会列出先 OFF 再检查的步骤）；某个已安装文件被本地修改过；源文件与 `SHA256SUMS` 不一致；新版本才保留的优先级上有别人的规则（`IPv4 策略路由优先级 … 已被其他规则占用；新版本开启会拒绝（…）。请先把这些规则移到其他优先级（ip -4 rule show 列出它们）`，IPv6 同样），找出使用者，把规则移走后重跑，不要删除别人的规则；zone `20262` 中有本功能留下、但没有 DNS 标记的连接，2026-11-14、2026-11-15 版的 OFF 删不掉它们，等它们自行过期（UDP 约 30 秒，TCP 最长约 5 分钟）后重新运行 `--check` 即可，zone 中没有别人的连接时输出也给出立即删除的 `conntrack -D` 命令。

检查通过后升级（改动已安装文件，不改网络）：

```bash
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --install
```

`--install` 只在干净的 OFF 下执行：先把要替换的文件和 `state.json` 备份到新建的 `/var/backups/xq-proxy-before-upgrade-<UTC 时间>-<随机>/`（0700，`manifest.json` 记录路径、sha256、权限、属主和发布版本，`upgrade.log` 保存全部输出），再逐个原子替换，单元有变化时 `systemd-analyze verify` 后 `daemon-reload`（只改了权限、属主时只 `daemon-reload`），最后核对回读的哈希、`NeedDaemonReload=no`、systemd 加载的核心单元带三项能力并以 root 执行 `prepare` 和 `attach`（`已核对：systemd 加载的 xq-proxy.service 给代理核心所需的能力，并以 root 执行 prepare 和 attach`；不符时报 `systemd 加载的 xq-proxy.service 不能按新版控制器的要求启动代理核心：…` 并按备份恢复），以及新控制器的 `status` 返回 0、仍是干净的 OFF。任何一步失败（包括 Ctrl-C、关闭终端和 SIGTERM）都按备份自动恢复；进程被杀或机器停止而没记下结果时，再运行一次 `--install` 会补做验证。它从不启停服务，也不执行 on/off。成功时输出 `升级完成：代理保持 OFF，网络和服务没有改动。`，随后以 `下一步请在自己的终端执行（开启后 WSL 发往公网的流量经过 TUN，私网地址直连；依赖本机网络的会话会受影响）：` 开头打印下面的验收步骤和回滚命令；升级事件记在 `xq-proxy-upgrade` 标签下。

然后按它打印的步骤与第 9 节标准顺序验收（改动网络）：

1. 新开一个 Bash 终端，或在本终端执行 `source ~/.bashrc`：`proxy.bash` 已更新，之前打开的终端（包括执行升级的这个）里仍是旧版 `xq_proxy*` 函数，下面几步要用新版。`xq_proxystatus x; echo $?` 打印 `用法：xq_proxystatus [--local|--quick|--fingerprint]` 并输出 2，且 `xq_proxystatus --fingerprint` 无需密码即可输出 5 个文件的指纹，就说明已是新函数。
2. `xq_proxyon`：应返回 0 并显示公网出口 IP。
3. `xq_proxystatus`：应返回 0，`代理状态：已开启（公网经代理；私网直连）`，没有 `检查异常：` 行，DNS 行为 `127.0.0.1:40`，默认 DNS 探测成功；另可运行免密码快速查看 `xq_proxystatus --quick` 与普通用户只读验收 `python3 -I -B "$XQ_WSL_TUN/scripts/xq-proxy/tests/host-accept.py" --expect on`。
4. `systemctl show -p MainPID --value xq-proxy.service` 记下核心 PID；再执行一次 `xq_proxyon`，PID 应不变。
5. **保持 ON（不要先 `xq_proxyoff`）**，按第 9 节记下 `cat /proc/sys/kernel/random/boot_id` 并在 Windows PowerShell 查看 `wsl --list --verbose`，然后执行 `wsl --terminate <发行版名>`（或 `wsl --shutdown` 冷启动虚拟机）完整重启；重新进入后先不要 ON：核对新的 `boot_id`、`xq_proxystatus` 应为 OFF、执行第 9 节的 OFF 态 DNS（`getent ahostsv4 ip.sb`）与直连 HTTPS（`curl --disable -4 --connect-timeout 5 --max-time 15 https://icanhazip.com`）检查，并确认 `sudo journalctl -b -t xq-proxyctl --no-pager` 中有 `boot-off completed: … controller <新控制器 sha256 的前 12 位>`（修订 F 为 `2286fa54b7c1`，修订 E 为 `b326a0d8d087`，修订 D 为 `51cacb56db50`；WSL 虚拟机未重启时，`-b` 也会列出旧版控制器写下的 `boot-off completed`，只认带新版控制器前缀且时间在本次启动之后的那一条）。
6. `xq_proxyon`，然后 `xq_proxystatus`（返回 0 且默认 DNS 探测成功），并在**第二个终端**执行 `xq_proxystatus` 与 `getent ahostsv4 ip.sb` 确认新会话不关闭代理且解析正常。
7. `xq_proxyoff`，然后 `xq_proxystatus`：应为已关闭、没有残留；`xq_proxyoff` 最后打印 `直连出口 IP：…` 并返回 0（可运行 `python3 -I -B "$XQ_WSL_TUN/scripts/xq-proxy/tests/host-accept.py" --expect off` 复核）。

`proxy.bash` 没有变化的升级不打印第 1 步，其余各步顺延（2026-11-27 修订那次升级就是这样）。第一次 ON 之前，可以再人工核对 systemd 加载的核心单元（`--install` 已经核对过）：

```bash
systemctl show xq-proxy.service --property=ExecStartPreEx,ExecStartPostEx,NeedDaemonReload
```

应有 `ExecStartPreEx={ path=/usr/local/sbin/xq-proxyctl ; argv[]=/usr/local/sbin/xq-proxyctl prepare ; flags=privileged ; … }`、`ExecStartPostEx={ path=/usr/local/sbin/xq-proxyctl ; argv[]=/usr/local/sbin/xq-proxyctl attach ; flags=privileged ; … }` 和 `NeedDaemonReload=no` 三行（顺序可能不同，`…` 是运行信息）。

第 5 步必须保持 ON 再重启：从 OFF 直接重启时，启动复位没有东西可复位，日志却同样记 `boot-off completed: owned DNS mappings, routes and guard removed (0 rules, 0 routes…)`，只能证明新版 `boot-off` 运行并过了启动门槛，不能证明它能把 ON 复位为 OFF（`wsl --shutdown` 冷启动时内核本来为空、计数同样为 0，复位以重启前最后一条为 `on completed`、重启后为 OFF 为证）。另按第 8 节核对 DNS 接管（端口 40、四条链、黑洞路由、策略规则）、私网直连、从 Windows 经 WSL IP 访问 WSL 内的服务和 OFF 后的恢复。

从 2026-11-14 或 2026-11-15 版本升级时，升级前的 OFF 由旧控制器执行：它会停止 `xq-proxy-boot.service`，完成日志也不带控制器后缀（从 2026-11-27 修订升级时，旧 OFF 已不停止这个单元，它保持 `active`）。所以升级后到重启那一步之前，`systemctl is-active xq-proxy-boot.service` 显示 `inactive` 是正常的：单元仍然启用，下次启动照常运行。在那之前不要手动启动或重启它，也不要执行 `systemctl isolate multi-user.target` 或 `systemctl default`，否则新版 `boot-off` 会因系统已在运行而拒绝，单元变为失败（见第 9 节）。新版 OFF 不再停止这个单元，这一点重启之后才看得到：ON、OFF，再执行 `systemctl is-active xq-proxy-boot.service`，应仍为 `active`。

要回到升级前的版本，同样先 `xq_proxyoff`，在干净的 OFF 下执行（改动已安装文件）：

```bash
sudo python3 -I "$XQ_WSL_TUN/scripts/xq-proxy/upgrade.py" --rollback /var/backups/xq-proxy-before-upgrade-<UTC 时间>-<随机>
```

`--rollback` 校验清单和每个备份副本的 sha256，拒绝覆盖升级之后又被改动的文件，放回原文件，必要时 `daemon-reload`；状态文件保持现状。完成时输出 `回滚完成：代理保持 OFF，网络和服务没有改动。`。它把自己的输出写成备份目录中的 `upgrade.log`，覆盖 `--install` 留下的记录；要保留安装记录，回滚前先复制出来。这次替换了 `proxy.bash` 时它也放回旧文件，之后新开终端或 `source ~/.bashrc` 才是旧函数。升级过不止一次时从最新的备份开始回滚：较早那次装上的文件已被后来的升级替换，`--rollback` 拒绝用较早的备份，直到较新的回滚完成（原机器：先用 2026-12-11 那次的备份 `/var/backups/xq-proxy-before-upgrade-20261211T151600Z-aa47182a` 回到 2026-11-28 修订，再用 2026-11-29 那次的备份 `/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9` 回到 2026-11-27 修订，才能再用 2026-11-28 02:18 那次的回到 2026-11-14 版本）。

`upgrade.py` 的测试：离线部分是第 7 节的 `python3 -B tests/test_upgrade.py`；另有一部分在新建的网络命名空间中对真实的 `ip`、`nft`、`conntrack` 演练残留检查、`--install` 和 `--rollback`，文件写在临时目录，遇到除 `lo` 外还有接口的命名空间（例如宿主）就拒绝：

```bash
cd "$XQ_WSL_TUN/scripts/xq-proxy"
unshare --user --map-root-user --net python3 -I -B tests/test_upgrade.py --netns
sudo unshare --net python3 -I -B tests/test_upgrade.py --netns
```

只有 root 形态能核对“当前命名空间不是宿主”，无 root 形态跳过这一项并说明原因。2026-11-28 对 2026-11-28 修订：无 root 形态 6 项 `OK`（需要 root 的 1 项跳过），root 形态 6 项 `OK`；修订 B 相同。2026-12-09 对修订 C：无 root 形态 7 项 `OK`（1 项跳过），root 形态 7 项 `OK`（用户运行）；修订 D 没有改它和 `upgrade.py` 的升级路径，无 root 形态结果相同。

2026-11-27 在原机器上只读运行过两项检查：`upgrade.py --check` 计划替换控制器（2026-11-14 发布版 `6bf4c30a…` → 新版）和 `xq-proxy.service`（`c1d5352a…` → `bb58a34d…`），`xq-proxy-boot.service` 和 `proxy.bash` 不变，需要 `daemon-reload`，当时因代理为 ON、`SHA256SUMS` 尚未更新而拒绝；`install.py --check` 因已有部署而拒绝。两者都符合预期。2026-11-28 原机器按本节从 2026-11-14 版本升级到 2026-11-27 修订并通过验收（那次 `proxy.bash` 没有变化，`upgrade.py` 打印的是第 1–5 步，下面的步骤号按那次的编号），经过见 [部署记录](WSL-全流量代理部署记录.md) 的“2026-11-28 部署与验收”：02:18 由 2026-11-14 控制器 OFF 后，`--check` 通过（zone `20262` 中没有连接，不用等待）；02:18:37 `--install` 替换控制器和 `xq-proxy.service`，备份在 `/var/backups/xq-proxy-before-upgrade-20261128T101837Z-84966252`；第 1–4 步在 02:18–03:17 通过（重复 ON 后核心 PID 不变，新版 OFF 干净）；第 5 步按上面建议的顺序先 ON 再停止发行版，03:18:47 记录 `boot-off completed: …; controller 13d565953691`，重新进入后为 OFF、返回 0；第 9 节的检查也已完成（这次虚拟机没有随发行版重启，第二终端检查由 Claude 复现，见第 9 节）。

2026-11-29 原机器按本节从 2026-11-27 修订升级到 2026-11-28 修订并通过验收（那次 `proxy.bash` 有变化，`upgrade.py` 打印的是旧版编号第 1–6 步），由用户在自己的终端执行，经过见 [部署记录](WSL-全流量代理部署记录.md) 的“2026-11-29 部署与验收”，按原机器写出的命令、预期输出和失败时的处理见同一记录的“2026-11-28 修订（2026-11-29 部署到本机）”：约 00:32:54 由 2026-11-27 控制器 OFF 后为干净的 OFF，`--check` 通过（计划替换控制器、`xq-proxy.service` 和 `proxy.bash`，启动复位单元不变，需要 `daemon-reload`）；00:33:05 `--install` 的输出与记录的预测逐行一致，备份在 `/var/backups/xq-proxy-before-upgrade-20261129T083305Z-75ff7da9`；`source ~/.bashrc` 之后 00:33:17 第一次 ON 健康；00:40–00:46 重复 ON 后核心 PID 不变，新版 `xq_proxyoff` 返回 0、OFF 干净，重启那一步先 ON 再重启（`boot_id` 没有记下），这次虚拟机冷启动，00:44:37 记录 `boot-off completed: …; controller a744affb0ad6`，重新进入后为 OFF。另按第 8 节核对了私网直连（`ping` Windows 宿主，`output` 链第 11 条计数增加）和从 Windows 经 WSL IP 访问 WSL 内的服务（`curl.exe` 得到 200）。重启之后没有做第 9 节的 OFF 联网检查和第二终端检查（见第 9 节）；`--rollback` 没有执行。

2026-12-04 本机（`workpcchris`）按本节从 2026-11-28 修订升级到 2026-12-04 修订 A 并通过验收：干净 OFF 后 `--check` 通过、`--install` 备份至 `/var/backups/xq-proxy-before-upgrade-20261204T093745Z-85d9f3f5`，OFF 态 `tests/host-accept.py --expect off` 12 PASS；随后实机演练 `--rollback` 回退至 2026-11-28 修订成功，再执行 `--install` 升级至修订 A（备份 `/var/backups/xq-proxy-before-upgrade-20261204T093747Z-768bdda7`）；`xq_proxyon`（通过 `DOH_PROBE`）、重复 ON 保持核心 PID 不变、`systemctl kill -s KILL xq-proxy.service` 自动自愈恢复（`NRestarts=1`）、`xq_proxyoff` 后不自启、再 `xq_proxyon` 后 `tests/host-accept.py --expect on` 21 PASS / 0 FAIL / 0 UNVERIFIED（公网 `203.0.113.1` 假 ping 已消除）；17:58 在 ON 状态下 `wsl --shutdown` 冷启动，新版 `boot-off`（`controller 6b45c3c2b2e1`）复位为 OFF，再 `xq_proxyon` 恢复健康。

2026-12-05 本机（`workpcchris`）按本节从 2026-12-04 修订 A 原地升级到 2026-12-05 修订 B（`--install` 备份至 `/var/backups/xq-proxy-before-upgrade-20261205T124437Z-e666ee68`，替换 `xq-proxyctl` `a77a5d894e08…` 与 `proxy.bash` `1a42807ada7f…`，两个单元不变）：OFF 态 `tests/host-accept.py --expect off` 13 PASS，新交互式终端免密码 `--fingerprint`/`--quick` 正常，新版首次 `xq_proxyon` 与重复 ON（MainPID `342078` 不变）、ON 态 `tests/host-accept.py --expect on` 22 PASS / 0 FAIL / 0 UNVERIFIED、第二终端解析以及升级后 `upgrade.py --list`（3 个升级备份 + 1 个首次安装备份）全部通过。重启后首次 ON 前的 OFF 直连联网与新版 `controller a77a5d894e08` 的 `boot-off` 留待下一次计划中的 Windows 侧重启补录。

2026-12-09 本机按本节从修订 B 升级到修订 C（只替换控制器，不需要 `daemon-reload`，备份 `/var/backups/xq-proxy-before-upgrade-20261209T075525Z-2ef8a013`）：OFF 13 条、ON 22 条 PASS，ON 状态下 `wsl --shutdown` 冷启动后 `boot-off`（`controller 072373a8e6c1`）复位为 OFF，OFF 联网和第二终端检查正常。修订 C 起，`--list` 中若有 `rolling-back`、`rollback-failed`、`restore-failed` 记录，`--check` 和 `--install` 会拒绝，直到按提示执行该备份的 `--rollback`、核验通过并记下 `rolled-back`。部署步骤和预期输出见[部署记录](WSL-全流量代理部署记录.md)的“2026-12-09 修订（修订 C）与验收”。

2026-12-09 晚些时候本机按本节从修订 C 升级到修订 D（19:06 `--install`，替换控制器 `072373a8…` → `51cacb56…` 和 `xq-proxy.service` `a8eeb9fe…` → `db2771ef…` 并执行 `daemon-reload`，`proxy.bash` 不变，备份 `/var/backups/xq-proxy-before-upgrade-20261209T110647Z-41fd7157`）：OFF 13 条、ON 22 条 PASS；核对新单元的 `SIGHUP` 行为（`sudo systemctl kill -s HUP xq-proxy.service` 后核心 MainPID `94202` 不变，服务 journal 记 `reload service: decode config at stdin`，紧接着 `host-accept.py --expect on` 22 条 PASS）；ON 状态下重启 WSL（虚拟机冷启动）后 `boot-off`（`controller 51cacb56db50`）复位为 OFF，重启后再 ON 22 条 PASS。第 3 步的 `xq_proxystatus`、第 4 步的重复 ON、第 5 步重启前记 `boot_id` 和重启后的 OFF 联网检查、第 6 步的 `xq_proxystatus` 和第二终端检查、第 7 步的 OFF 都没有做（第一次 ON 之后和重启后再 ON 之后各跑了一次 `host-accept.py --expect on`，见部署记录）。完整记录见[部署记录](WSL-全流量代理部署记录.md)的“2026-12-09 修订（修订 D）与验收”与[配套脚本说明的“2026-12-09 修订 D”](scripts/xq-proxy/README.md#2026-12-09-修订-d)。

2026-12-10 本机按本节从修订 D 直接升级到修订 F（15:47 `--install`，只替换控制器 `51cacb56…` → `2286fa54…`，不需要 `daemon-reload`，`proxy.bash` 不变，备份 `/var/backups/xq-proxy-before-upgrade-20261210T074753Z-3eb17690`；修订 E 没有单独部署）：升级前在 ON 状态下运行的 `--check` 拒绝（返回 1，没有改动）；OFF 后 `--check`、`--install` 通过，`sudo xq-proxyctl check` 为 3；第 2–4 步：ON 健康，`xq_proxystatus` 健康，`check` 为 0，`status --upstream` 为 0，`host-accept.py --expect on` 22 条 PASS，重复 ON 后核心 MainPID 不变；第 5 步：ON 状态下重启发行版（内核不变）后 `boot-off`（`controller 2286fa54b7c1`）删掉 ON 留下的 17 条规则、2 条路由和防直连表，复位为 OFF，随后虚拟机冷启动，重新进入后 `xq_proxystatus` 为 OFF；第 6 步的 ON 健康，`check` 为 0、22 条 PASS。第 5 步重启前记 `boot_id` 和重启后的 OFF 联网检查、第 6 步的 `xq_proxystatus`（由 `check` 代替）和第二终端检查没有做；第 7 步的 OFF 在 16:50 补做：修订 F 拆掉运行中的 ON，`host-accept.py --expect off` 13 条 PASS，`check` 为 3，`status --upstream` 为 0，OFF 联网检查（`getent`、直连的 `curl`）正常，再 ON 22 条 PASS。完整记录见[部署记录](WSL-全流量代理部署记录.md)的“2026-12-10 修订（修订 F）与验收”与[配套脚本说明的“2026-12-10 修订 F”](scripts/xq-proxy/README.md#2026-12-10-修订-f)。

2026-12-11 原机器（America/Los_Angeles 时间）按本节从 2026-11-28 修订直接升级到修订 F（07:16:00 `--install`，替换控制器 `a744affb…` → `2286fa54…`、`xq-proxy.service` `0014f835…` → `db2771ef…` 和 `proxy.bash` `b581cc3e…` → `1a42807a…` 并执行 `daemon-reload`，启动复位单元不变，备份 `/var/backups/xq-proxy-before-upgrade-20261211T151600Z-aa47182a`；没有经过修订 A 至 D，这是第一次在真机上走这条路径），由用户在自己的终端执行：升级前在 ON 状态下只读运行的 `--check` 拒绝（返回 1，没有改动），修订 F 的 `host-accept.py --expect on` 对 2026-11-28 修订的部署为 18 条 PASS、4 条 FAIL（三个部署指纹，以及公网 ICMP：`ping 203.0.113.1` 收到核心伪造的回应）；2026-11-28 控制器 OFF 后 `--check`、`--install` 通过，`source ~/.bashrc`，`host-accept.py --expect off` 13 条 PASS，`sudo xq-proxyctl check` 为 3；ON 健康，`host-accept.py --expect on` 22 条 PASS（公网 ICMP 没有回应），`check` 为 0；ON 状态下 `wsl --shutdown` 冷启动后记 `boot-off completed: … (0 rules, 0 routes, guard table absent, core not running); controller 2286fa54b7c1`，重新进入后 `xq_proxystatus` 为 OFF，再 ON 22 条 PASS，`check` 为 0、`status --upstream` 为 0。`upgrade.py` 打印的步骤中，重复 ON（PID 不变）和最后的 OFF 没有做；重启之后没有做第 9 节的 OFF 联网检查和第二终端检查。经过见[部署记录](WSL-全流量代理部署记录.md)的“2026-12-11 原机器升级到修订 F 与验收”。
