# Docker Ubuntu TUN

这套方案用于 `~/docwork.sh` 启动的开发容器。容器内所有用户的公网 IPv4 TCP 和 UDP 连接都经 `sing-tun0` 转发给 `192.168.5.34:4066` 的无认证 SOCKS5 服务。普通公网 DNS 由 sing-box 接管，经同一代理发送 DoH 查询。`10.0.0.0/8`、`172.16.0.0/12` 和 `192.168.0.0/16` 三段私网，以及 `169.254.0.0/16` 链路本地和 `224.0.0.0/24` 链路本地多播，均使用容器原有路由。本机回环照常工作。

`entrypoint.sh` 先装好或补齐拒绝公网直出的路由和策略规则，并核对结果。表 `2022` 或规则里有无法识别的条目、装不上时容器退出，SSH 不会启动。随后核对 TUN 名称和子网没有被占用、上游有路由，再启动 sing-box：TUN 具备配置的地址且接口标志含 `UP`，才安装转发路由，并重新核对整套规则和选路。每次启动只读一次配置：`config.py` 校验通过的字节经随机临时文件以 `0600` 写到 `/run/docker-tun.json`，策略、`sing-box check`、加载记录和核心用的都是这一份，核心从标准输入读取它，所以 `SIGHUP` 不会让核心重读配置、重建 TUN 而丢掉表 `2022` 里的转发路由。第一次启动 sing-box 之后开放 SSH，不论它是否成功。公网 IPv6 在容器中禁用，公网 ICMP 被拒绝（公网 `ping` 不通是预期的，SOCKS5 传不了 ICMP）。

路由之外还有第二层出站过滤（2026-12-08，B 批）：入口每次启动核心之前，用 `iptables-legacy` 让容器的 `OUTPUT` 链最先跳到 `docker-tun-egress`，那里只放行回环、TUN、直连网段和（在直连网段外时）上游的 `/32`，其余丢弃；`FORWARD` 链最先跳到 `docker-tun-forward`，全部丢弃。前者堵住路由挡不住的一条路：强绑网卡（`SO_BINDTODEVICE`、`IP_PKTINFO`、`IP_UNICAST_IF`、`ping -I eth0` 等，后三种普通用户也能用）的套接字遇到拒绝路由时，内核把目的地当作同一链路上的地址，在 `eth0` 上用 ARP 问它，有设备应答（代答 ARP 的宿主、macvlan 下的局域网）就发出去，不做 ARP 的网卡（ipvlan L3）则直接发出（见[已知限制](#已知限制)）。后者是因为容器的 `ip_forward` 继承自宿主、为 1：同一网桥上的其他容器或宿主把路由指向本容器时，可以借它进代理；丢弃之后什么都转发不出去，只是 TTL 用尽、需要分片这类 ICMP 回应仍会发给直连网段内的对端（内核在转发钩子之前发出），与关掉 `ip_forward` 的区别仅此而已。用丢弃而不是拒绝（不必再加载内核模块），所以强绑网卡的 UDP、ICMP 发送立即得到 `EPERM`；`SO_BINDTODEVICE` 绑定的 TCP 连接（要有 `CAP_NET_RAW`，即容器里的 root）原来约 3 秒就以 `No route to host` 失败，现在要挂起约 127 秒才以 `Connection timed out` 失败。这一层防的是容器里的其他进程（普通用户，以及只是绑了网卡的 root 程序），不防 root 和核心本身：它们有 `NET_ADMIN`，能改写这两条链；容器里仍持有 `NET_RAW` 的其他进程还能用 `AF_PACKET` 直接发帧，绕过整个 IP 层。两条链只按出口接口和目的地址匹配，只用到 `ip_tables`、`iptable_filter` 两个内核模块：前者要宿主已经加载（Docker 用 iptables-legacy 时就会加载，本机如此；`install.sh` 会检查），后者由宿主内核按需提供。链装不上（例如镜像缺 `iptables`）或装上后核对不对时只报告：日志里是 `the egress filter is not in place`，`docker-tun-status` 和 `HEALTHCHECK` 的「出站过滤」失败，核心照常启动。链缺了，强绑网卡的路一样开着，停掉核心也堵不上它，而补装 `iptables` 要经 TUN 下载。

sing-box 退出、被杀、起不来，或者配置写坏（JSON 读不出来、TUN 子网被占用等）时，容器和其中的会话继续运行。没有 TUN 时拒绝路由挡住公网，局域网和 SSH 照常，可以登录进去修；入口按 2、4、8 秒直到 30 秒的间隔在原地重启 sing-box，每次启动前先核对并补回规则和拒绝路由。只有这一步做不到（例如出现无法识别的策略规则）时容器才退出，由 Docker 重启。sshd 也一样：它退出、`sshd -t` 不接受配置，或者主机密钥生成不了（例如磁盘满）时，容器照常运行，入口约每 10 秒重试一次，修好后 SSH 自动开放；反复出现的同一个错误只记一次日志。sing-box 以专用账号 `docker-tun-core`（UID、GID 都是 990，没有附加组）运行，新版入口只保留 `NET_ADMIN`（作为 ambient 能力带过 `exec`，已部署的 B 批镜像还保留 `NET_RAW`），并设置 `no_new_privs`：它改不了属于 root 的文件，包括入口、策略和 `HEALTHCHECK` 每 60 秒以 root 运行的 `docker-tun-status`，也就无从借它们以完整的 root 身份改写挂载进来的宿主家目录。入口把核心每次启动的结果写进 `/run/docker-tun.state`：在运行（PID 和启动时刻）、正在启动，或者没有运行（哪一步失败、连续第几次、下次何时启动）。

`docker-tun-status` 从容器的 sing-box 配置读取接口与上游地址，逐项报告 TUN 标志与地址、整套策略规则和拒绝路由、出站过滤（以 root 运行时核对两条链；普通用户读不了 iptables 规则，这一项为 `[WARN]`）、IPv6、核心进程（入口记录的那个进程是否还在、是否以 `docker-tun-core` 运行、权限是否只保留 `NET_ADMIN` 并带 `no_new_privs`；没在运行时说明原因和下次启动时间）、核心加载的配置和二进制是否就是磁盘上的、部署文件和配置目录是否只有 root 能改写（符号链接一律算异常）、22 端口是否由 root 监听（读内核的套接字表，不连接）、公网与直连选路（区分被拒和直连）、SOCKS5 上游转发（直连上游，依次做握手、`CONNECT` 到核心的 DoH 服务器、按配置的名称做 TLS、发一个 DoH 查询，失败时指出是哪一步）、默认 DNS 的实际路由与应答，以及禁用显式代理的 HTTPS 探测。上游故障时可继续从局域网 SSH 登录执行诊断。

## 按场景选择

以下命令均在 **Docker 宿主机**执行（容器已在运行且 `docker ps` 显示 `healthy` 时无需额外操作）：

- **新机器首次部署**：进入 `WIKI/DOCKER_TUN` 目录运行 `bash install.sh`，按提示输入无认证 SOCKS5 地址和端口（见[一键配置](#一键配置)）。
- **本机已有 `ubuntu22-dev-env-tun:checked` 镜像，用它新建容器**：运行 `~/docwork.sh`（仓库副本见 [`docwork.sh`](docwork.sh)）。它执行的是 `docker run`，只有 `my-vscode-sandbox` 这个容器名空闲时才能用；同名容器已存在（无论运行还是停止）时不要运行它，改按下述场景处理。
- **现有容器已停止，或日常重启**：已停止时运行 `docker start my-vscode-sandbox`；日常重启运行 `docker restart my-vscode-sandbox`（见[已创建容器的重启](#已创建容器的重启)）。
- **保留现有容器里的软件和配置并重建镜像、替换容器**：进入 `WIKI/DOCKER_TUN` 目录，先运行 `bash rebuild.sh --check`，通过后再运行 `bash rebuild.sh`（见[重建镜像](#重建镜像)；若不改镜像和直连网段、只把本目录四个脚本原地更新进现有容器写层，可运行 `bash upgrade.sh --check` 与 `bash upgrade.sh`，见[原地升级](#原地升级)）。

## 在其他机器上首次部署

以下命令适用于已安装 Docker Engine 的 Linux x86_64 宿主机。新机可以从官方 Ubuntu 22.04 镜像开始，首次启动时创建容器和家目录数据卷。原开发机已有同名容器时，请看下方「迁移已有开发容器」。

### 一键配置

将本目录放到新机后，在 Docker 宿主机执行：

```bash
bash ~/vpsinit/WIKI/DOCKER_TUN/install.sh
```

按提示输入**无认证 SOCKS5 节点的 IPv4 地址和端口**。这两项均为必填。交互终端随后会提示输入 SSH 客户端公钥文件路径；回车跳过时可通过 `docker exec -it --user dev my-vscode-sandbox bash` 登录。也可在运行前指定公钥和 SSH 的宿主端口：

```bash
bash ~/vpsinit/WIKI/DOCKER_TUN/install.sh --pubkey ~/client-ed25519.pub --ssh-port 2222
```

加 `--check` 只做构建之前的检查（配置、Docker、TUN 设备、同名容器、上游 HTTPS），不改动宿主机。

宿主机需要 Bash、Python 3、curl、tar、sha256sum、可访问的本地 Docker Engine 和 `/dev/net/tun`（核心以 UID、GID 990 读写设备；常见设置为 root:root、模式 `0666`）；宿主内核要已加载 `ip_tables`（Docker 用 iptables-legacy 时就是这样，否则先 `sudo modprobe ip_tables`，并写进 `/etc/modules-load.d/` 让开机自动加载）。`install.sh` 在构建前检查内核接口。普通本地 Docker 按设备的属主、属组和模式核对 990 的读写位；Docker 使用用户命名空间时会提示权限待容器启动后实测。使用公钥时还需 `ssh-keygen`。脚本先在临时目录生成并校验专属配置，再验证 SOCKS5 上游能转发 HTTPS，经代理下载并校验 sing-box，随后构建镜像、创建容器、等待 TUN 和 SSH 就绪并运行 `docker-tun-status`。已有官方归档可传入 `--archive /path/to/sing-box-1.14.4-linux-amd64.tar.gz`。镜像构建仍需能获取 Ubuntu 基础镜像和软件包。

默认容器名为 `my-vscode-sandbox`，SSH 用户为 `dev`，宿主端口为 `16798`，家目录使用卷 `docker-tun-home`。成功后镜像标记为 `ubuntu22-dev-env-tun:installed`，容器重启策略设为 `always`。发现同名容器时脚本在构建前退出。启动或验收失败时会打印日志并清理本次创建的容器，保留家目录卷。仓库中的 `sing-box.json` 可继续作为下一台机器的模板；本机输入的上游只写进镜像，以后升级请用下文的方法，它们会保留容器自己的配置。

### 准备文件和代理

在新机检出包含本目录的仓库。如果改动还在原机的工作区，可以从**原机**传输部署目录。把 `new-host` 换成新机的 SSH 地址；两端需有 rsync。

```bash
target=new-host
ssh "$target" 'mkdir -p ~/vpsinit/WIKI/DOCKER_TUN' &&
rsync -a --exclude='/bin/' --exclude='/.core.*/' \
  ~/vpsinit/WIKI/DOCKER_TUN/ "$target:vpsinit/WIKI/DOCKER_TUN/"
```

手工构建前，在新机宿主运行同一套环境与上游预检，按提示输入本机要使用的 SOCKS5 地址和端口。

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN && bash install.sh --check
```

`192.168.5.34:4066` 是原部署的局域网代理。换上游时只需修改 `sing-box.json` 中 SOCKS5 出站的 `server` 和 `server_port`，并在预检时输入相同地址。启动器和诊断命令都读取该配置。上游在直连范围外时，会为其单个 IPv4 地址添加查主路由表的策略规则；这项例外对容器内访问该地址的所有端口生效。若与现有网络重叠，在同一 JSON 中调整 TUN 的 `address` 后再启动。`config.py` 在构建、启动和诊断时都会拒绝开启 `auto_route`、DNS 不经 SOCKS5 出站，或者 TUN 入站的 TCP 与 UDP 53 端口未排在其他转发/拒绝规则之前、由 `port` 写明 53 且不带其他条件的规则接管（`hijack-dns`）的配置。任何 `hijack-dns` 规则都必须只用 `port` 列出端口且不能取反：省略 `port`、写成 `[]` 或 `null` 时核心不看端口，普通业务的 TCP/UDP 也会被当成 DNS 接走；`port: 0` 与 `[0]` 相同，不接管 53；同一条规则里的 `port_range` 和 `rule_set` 所含的端口与 `port` 取并集而不是交集，所以接管规则不能带它们，排在接管规则前面、带了它们的规则也按可能接走 53 处理（都用本仓库的 sing-box 1.14.4 实测过）。任何 `hijack-dns` 之前都不能有改写目的端口（`override_port`）的 `route-options` 规则：核心让后面的规则按改写后的端口匹配，实测 8443 被改写成 53 后当成 DNS 接管。`port` 列表里只能是 0–65535 的整数（核心把列表里的 `null` 读成 0）。TUN 的 `dns_mode` 只能是默认或 `disabled`：其他模式会在路由规则之前，把发往 TUN 下一个地址（`172.31.255.2`）的 UDP 不分端口当成 DNS 接管（据 1.14.4 源码）。配置里的键必须是小写 ASCII（`$schema`、`alterId` 和 `headers` 这类映射里用户自己的键除外），同一对象里也不能重复同一个键：核心读键时不分大小写，同一个键出现两次时还会合并对象，而 `config.py` 只看到其中一个。实测 `"Server"` 改掉了核心实际连接的上游，`"Action": "hijack-dns"` 把一条 `reject` 变成了 DNS 接管，第二个 `route` 保留了第一个里的 `auto_detect_interface`，这些配置都能通过 `sing-box check`。核心也只能有这一个 SOCKS5 出站，不能有 `endpoints`，不能绑定网卡（`bind_interface`、`default_interface`、`auto_detect_interface`），DNS 服务器不能为空。还必须有一条不带其他条件的规则拒绝全部 ICMP（`method` 只能是默认或 `drop`，`reply` 会自己应答），而且排在任何可能接走 ICMP 的规则之前：ICMP 一旦到了 SOCKS5 出站，核心自己的协议栈会替任何公网地址应答 `ping`，上游断了也显示在线（WSL 方案用同一版本核心实测过，2026-12-07 Docker 宿主机上的循环测试对照也是如此）。排在它前面的规则只能是只做标记的（`sniff`、`resolve`、`route-options`）、`reject`、限定 TCP/UDP 的，或者按端口接管 DNS 的。

### 构建并启动新容器

手工部署使用与一键安装相同的 [SSH 基础镜像定义](Dockerfile.ssh-base)。它提供用户 `dev`、核心的账号 `docker-tun-core`（UID、GID 990）、网络工具（含 `iptables`）和 CA 证书；SSH 主机密钥在容器首次启动时生成。

```bash
docker build -t docker-tun-ssh-base:22.04 - < Dockerfile.ssh-base
```

在 `WIKI/DOCKER_TUN` 目录构建 TUN 镜像并启动。构建工具会下载并校验固定版本的 sing-box；已有官方归档时可以把文件路径传给 `prepare-core.sh`。宿主端口默认使用 `16798`，已被占用时修改 `-p` 左侧端口。

```bash
bash prepare-core.sh &&
docker build --build-arg BASE_IMAGE=docker-tun-ssh-base:22.04 \
  -t ubuntu22-dev-env-tun . &&
docker run -d \
  --name my-vscode-sandbox \
  --network bridge --dns 8.8.8.8 \
  --device=/dev/net/tun --cap-add=NET_ADMIN \
  --sysctl net.ipv6.conf.all.disable_ipv6=1 \
  --sysctl net.ipv6.conf.default.disable_ipv6=1 \
  --init -p 16798:22 \
  -v docker-tun-home:/home/dev \
  --restart always ubuntu22-dev-env-tun
```

在新机宿主上准备登录客户端的 **SSH 公钥**。把下面的路径换成实际的 `.pub` 文件。公钥保存在 `docker-tun-home` 卷内。

```bash
pubkey=~/client-ed25519.pub
test -s "$pubkey" &&
docker exec -i --user dev my-vscode-sandbox sh -c \
  'umask 077 && mkdir -p /home/dev/.ssh && cat >> /home/dev/.ssh/authorized_keys' < "$pubkey"
```

从局域网客户端用对应私钥执行 `ssh -p 16798 dev@新机IP`。随后按[验证路由与连通性](#验证路由与连通性)检查公网走 `sing-tun0`、私网走 `eth0`，并验证 DNS 和 HTTPS。

## 迁移已有开发容器

在 Docker 宿主机上执行。宿主的要求同上一节（`/dev/net/tun` 允许容器的 UID、GID 990 读写，内核已加载 `ip_tables`），镜像及已校验的 sing-box 构建目标为 Linux x86_64。基础镜像应含 `bash`、`iproute2`、`iptables`、`python3`、`curl`、`setpriv`（`util-linux`）、`openssh-server` 和 CA 证书，以及系统账号 `docker-tun-core`（UID、GID 都是 990）。缺 `iptables` 或这个账号时，构建在检查一步停下并说明；缺前面几样的，检查一步同样失败，只是不带说明。原开发镜像没有 `iptables` 和这个账号，所以先在旧容器里补上（命令同「重建镜像」的准备一步，把容器名换成旧容器的），下面的命令再把旧容器提交成新的基底 `ubuntu22-dev-env:pre-tun` 来构建；直接以原开发镜像为基底时，构建一定在检查一步停下。

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN &&
bash prepare-core.sh &&
docker commit my-vscode-sandbox ubuntu22-dev-env:pre-tun &&
docker build --build-arg BASE_IMAGE=ubuntu22-dev-env:pre-tun -t ubuntu22-dev-env-tun:candidate . &&
bash tests/docker-cycle.sh ubuntu22-dev-env-tun:candidate &&
docker tag ubuntu22-dev-env-tun:candidate ubuntu22-dev-env-tun:checked
```

`prepare-core.sh` 固定下载并校验 sing-box `1.14.4`。也可传入已下载的官方 `sing-box-1.14.4-linux-amd64.tar.gz`，校验规则相同。生成的核心保存在本地 `bin/`，由构建步骤复制进镜像。隔离测试通过之后才打 `:checked` 标签，`docwork.sh` 用的就是这个标签。

`docker commit` 把旧容器的写层整个带进新镜像，包括它写入 `/etc`、`/usr` 或 `/var` 的内容，可以先通过 `docker diff my-vscode-sandbox` 核对。

家目录由原有的 `/home/xuqian:/home/xuqian` 挂载保留。旧容器未保存到该挂载的 SSH host key 或系统配置，在使用原基础镜像重建时需单独迁移。

### 替换原容器

这是第一次换用 TUN 镜像时的手工步骤。容器已经在用本方案时，用「重建镜像」一节的 `rebuild.sh`，它按现有容器的设置建新容器、验收不过自动换回。

旧容器先改名、新容器先创建，都成功之后才停旧启新。`create` 失败时旧容器还在运行，先按[回滚](#回滚)把它改回原名，再重新执行。

```bash
old=my-vscode-sandbox-$(date +%Y%m%d-%H%M%S) &&
docker rename my-vscode-sandbox "$old" &&
echo "旧容器改名为 $old" &&
docker create \
  --name my-vscode-sandbox \
  --network bridge --dns 8.8.8.8 \
  --device=/dev/net/tun --cap-add=NET_ADMIN \
  --sysctl net.ipv6.conf.all.disable_ipv6=1 \
  --sysctl net.ipv6.conf.default.disable_ipv6=1 \
  --init \
  -p 16798:22 \
  -v /home/xuqian:/home/xuqian \
  --restart always \
  ubuntu22-dev-env-tun:checked &&
docker update --restart=no "$old" &&
docker stop "$old" &&
docker start my-vscode-sandbox
```

端口和数据卷按当前容器的实际参数填写，首次部署使用的 `docker-tun-home:/home/dev` 与原开发机的家目录挂载不同。任何一步失败都可以按[回滚](#回滚)恢复。

`--network bridge` 配合显式公网 DNS，使系统 DNS 请求能经过 TUN。SSH `16798` 从局域网或宿主访问。换到其他私网时，Docker 宿主仍需能访问 SOCKS5 出口。如果局域网或自定义 Docker 网段使用其他地址范围，将实际 CIDR 加入 `policy.py` 的 `DIRECT_CIDRS`（最多 10 段），入口和诊断都读取这一份；改过 `DIRECT_CIDRS` 后要用 `rebuild.sh` 重建（见「重建镜像」），`upgrade.sh` 只做原地更新、不负责变更直连段。从公网直接 SSH 连不进来（原因见[已知限制](#已知限制)），要先登录宿主，或走地址在直连网段内的 VPN。

## 验收与回滚

### 已创建容器的重启

容器保留了 `/dev/net/tun`、`NET_ADMIN`、IPv6 设置和 `always` 重启策略时，在 Docker 宿主机上：容器已停止时执行 `docker start my-vscode-sandbox` 启动；日常重启执行：

```bash
docker restart my-vscode-sandbox
```

启动器复用已有的拒绝路由和匹配的策略规则，只移除已知旧版本的特定规则，以及换上游之后留下的优先级 99 例外。遇到冲突时请用 `docker logs` 查看具体条目。要确认容器里的文件就是仓库里的版本，比较两边的哈希：

```bash
diff <(docker exec my-vscode-sandbox docker-tun-status --fingerprint) \
     <(python3 ~/vpsinit/WIKI/DOCKER_TUN/status.py --fingerprint)
```

没有输出表示一致。`sing-box.json` 一行不同是正常的：容器里是这台机器自己的上游。2026-11-30 以前的版本没有 `--fingerprint`。

### 换上游或改其他配置

不必重启容器。在容器里以 root 先在旁边生成新配置、检查通过后再整个换上，留一份旧的，然后让入口用它重新启动核心。换上游（把地址和端口换成新的）：

```bash
docker exec my-vscode-sandbox sh -ec '
  cd /etc/sing-box
  cp -p docker-tun.json docker-tun.json.old
  python3 -I /usr/local/lib/docker-tun/config.py docker-tun.json --set-proxy 192.168.5.35 4066 > docker-tun.json.new
  sing-box check -c docker-tun.json.new
  chmod 0644 docker-tun.json.new
  mv docker-tun.json.new docker-tun.json
  kill "$(pidof sing-box)"'
```

改其他配置时，同样把改好的文件放在 `docker-tun.json.new`，用 `python3 -I /usr/local/lib/docker-tun/config.py docker-tun.json.new` 和 `sing-box check -c docker-tun.json.new` 检查通过再 `mv` 过去。核心以 UID 990（`docker-tun-core`）运行，没有附加组：配置里要它读的文件（证书、本地规则集等）须对它可读；它要新建的文件，`config.py` 直接拒绝（写成文件路径的 `log.output`，`/dev/stderr` 也算文件；启用的 `experimental.cache_file`）；日志不写 `output` 或写 `"stderr"`，由 `docker logs` 收着，因为 `sing-box check` 不启动服务，发现不了它们在属于 root 的目录里建不出来，核心却会每次启动都失败。`kill` 发的是 `SIGTERM`；不要用 `kill -HUP`：核心从标准输入读配置，收到 `SIGHUP` 只会在日志里记一行 `reload service: decode config at stdin`，不会换配置。

SSH 会话不断，公网连接要重新建立。通常几秒后恢复（入口等 2 秒再启动核心），核心刚失败过时下一次启动最多再等 30 秒；之后运行 `docker-tun-status` 确认，看「核心进程」和「SOCKS5 上游转发」两项。新上游不通时放回旧配置：`cp -p docker-tun.json.old docker-tun.json` 后再 `kill` 一次。只适用于 2026-11-30 以后的入口，更早的入口在核心退出时结束容器。

改动只在容器写层生效：以后如果用旧镜像（`docwork.sh` 或 `docker run`）重建容器，会回到旧上游；而且因为 `HEALTHCHECK` 只做 `--local` 检查、不联网探测上游，`docker ps` 仍会显示 `healthy`。确认新上游可用后，再按下方「重建镜像」用 `rebuild.sh` 固化到镜像。

### 更新 sing-box 核心

`prepare-core.sh` 固定下载并校验 `1.14.4`。换版本要改它的三处：第 5 行的归档名、第 6 行的官方 SHA-256、第 18 行下载地址里的 `v1.14.4`。然后运行 `bash prepare-core.sh`，它校验归档、用新核心对仓库模板执行 `sing-box check`，结果放在 `bin/sing-box`；宿主机下载不了时可以在容器里运行，`bin/` 在共享的家目录里。

接着在宿主机上按下方「重建镜像」运行 `rebuild.sh`，加上 `--core bin/sing-box`（先 `bash rebuild.sh --check --core bin/sing-box`，通过后去掉 `--check`），否则装进新镜像的仍是容器里的旧核心。构建时用新核心对本机配置执行 `sing-box check`，`docker-cycle.sh` 和替换后的验收也都用它；容器里的配置、账号等照常核对，只有核心不再要求与容器里的相同。之后用 `docker exec my-vscode-sandbox sing-box version` 确认版本。不要直接替换运行中容器里的二进制。

### 修改容器内的 sshd 配置

先写 drop-in 或改配置文件，用 `sshd -t` 校验通过再发 `SIGHUP` 热重载，新开一个终端确认登录正常后再关闭旧会话：

```bash
docker exec my-vscode-sandbox sh -ec '
  /usr/sbin/sshd -t
  kill -HUP "$(cat /run/sshd.pid)"'
```

按 [Dockerfile.ssh-base](Dockerfile.ssh-base) 首次部署会关闭密码登录；从已有开发镜像迁移则保留原镜像的 `sshd` 登录策略（例如本机为方便同事临时使用而同时保留密码与公钥登录）。

配置改错了也不必慌：sshd 退出后容器照常运行，核心和容器里的其他进程都不受影响，`docker logs` 里有 `sshd rejects its configuration` 和 `sshd -t` 的报错，`docker-tun-status` 的「SSH 服务」一项失败。补建默认主机密钥报错时，入口先记下 `ssh-keygen could not make all default host keys`（去重），仍继续执行 `sshd -t`：现有密钥已满足配置时 SSH 照常开放，确实没有可用密钥时再由 `sshd -t` 拦下（`/run/sshd` 建不出时日志里是 `sshd lacks its run directory`）。在宿主机用 `docker exec` 改好文件（例如 `docker exec -it my-vscode-sandbox vi /etc/ssh/sshd_config.d/出错的文件.conf`）。入口约 10 秒内重新启动 sshd（sing-box 也在反复重启时可能再晚十来秒），sshd 稳定运行 10 秒后日志里出现 `SSH is open again`；以 `docker-tun-status` 的「SSH 服务」一项为准。

重载只用上面的 `kill -HUP`，不要用 `service ssh restart` 或 `/etc/init.d/ssh`：它会停掉入口管理的 sshd，另起一个后台 sshd 占住 22 端口。SSH 仍由那个后台 sshd 提供，但入口此后每次启动的 sshd 都会因端口被占而立即退出，日志里有一行 `exited right after it started`。`sshd -t` 查不出的错误（例如 `ListenAddress` 写了容器里没有的地址）也是这样表现。

2026-12-03 以前的入口不是这样：sshd 一退出整个容器就结束，在 `--restart always` 下反复重启，`docker exec` 也进不去。还在用旧入口的容器配置改错时，在宿主机先止住重启循环，把出错的文件取出来改好，再放回原处。`conf` 设为出错文件在容器里的路径，`sshd_config` 本身出错时就是 `/etc/ssh/sshd_config`：

```bash
conf=/etc/ssh/sshd_config.d/出错的文件.conf
docker update --restart=no my-vscode-sandbox &&
docker stop my-vscode-sandbox &&
docker cp "my-vscode-sandbox:$conf" ./sshd-fix.conf
# 在宿主机改好 ./sshd-fix.conf，然后：
docker cp ./sshd-fix.conf "my-vscode-sandbox:$conf" &&
docker start my-vscode-sandbox && sleep 5 &&
docker exec my-vscode-sandbox sh -ec "/usr/sbin/sshd -t; ls -ln '$conf'" &&
docker update --restart=always my-vscode-sandbox
```

`docker exec` 那一步失败说明配置仍有错，容器会再次停下，重复上面的改法即可。放回的文件应属于 root（`ls -ln` 显示 `0 0`）；不是时执行 `docker exec my-vscode-sandbox chown root:root "$conf"`。

### 原地升级

`upgrade.sh` 在 Docker 宿主机上把现有容器里的入口、策略、配置读取和诊断换成本目录的版本。镜像、端口、数据卷、写层里的软件、SSH 主机密钥、sing-box 核心及其配置都不变。

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN && bash upgrade.sh --check
```

通过之后：

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN && bash upgrade.sh
```

`--check` 比较文件、确认现有容器通过 `docker-tun-status`、用新的 `config.py` 读一遍容器里的配置、核对两边的直连网段相同，再以容器的镜像启动一个临时隔离容器、换上新文件运行 `tests/docker-cycle.sh`（四个部署文件与容器相同时，`--check` 也照常运行隔离循环测试；不带 `--check` 的正式运行在文件相同且诊断通过时直接返回 0）；它不停止、不改动现有容器。正式运行重复这些检查，把原来的文件备份到 `~/docker-tun-backup/`，然后停止容器、替换、启动并运行 `docker-tun-status`。容器里的会话会在这时断开。替换中途失败、被中断（包括终端断开）或验收不通过时自动放回原来的文件并重新启动，放回期间不理会 Ctrl-C。返回 0 才表示容器里已经是要装的文件并通过了验收。之后想退回，用它最后打印的 `--rollback` 命令。

B 批之后的加固可沿用上面的原地升级流程。新版 `config.py` 拒绝显式设置 TUN 入站的 `iproute2_table_index`，表 2022 由 `policy.py` 管理。先用 `--check` 验证现有配置和隔离容器，再正式升级。升级后在宿主机执行 `docker exec my-vscode-sandbox docker-tun-status --udp`，确认「核心进程」只列 `NET_ADMIN`，「UDP」为 `[PASS]` 且与 HTTPS 出口一致。升级脚本的默认验收不含 UDP，需回退时使用本次升级输出的完整 `--rollback` 命令。

- 宿主机要有 GNU tar、util-linux 的 `flock` 和 `setsid`、Python 3.6 以上；缺少时在停止容器之前就会退出。
- `upgrade.sh` 不变更直连段。要调整直连网段，先改好本目录 `policy.py` 的 `DIRECT_CIDRS`，再按「重建镜像」用 `rebuild.sh` 重做；若用 `upgrade.sh` 升级且两边直连段不一致，脚本会拒绝并提示重建。
- 升级被强行终止时（`kill -9`、断电），文件可能只换了一半，容器可能停着；断电或 Docker 服务重启之后，`--restart always` 会让它带着这些文件启动，可能反复重启。再运行一次 `bash upgrade.sh`，它会指出该放回哪个备份。
- 从停着的或者本来就没通过验收的容器放回时，没有可以退回的状态：装好备份里的文件，验收没通过也留着，并返回非零。这时换下的文件另存为带 `-unverified` 后缀的目录，只作留底。
- 文件以 root 属主写入：打包时显式设为 0，不依赖 `docker cp` 对宿主文件属主的处理。部署文件若能被普通用户改写，`docker-tun-status` 会报告 `[FAIL] 部署文件`。
- 容器的重启策略不是 `always` 时（例如某个步骤里设成 `no` 之后没有改回），脚本打印一行提醒和恢复命令 `docker update --restart=always`，升级照常进行。
- `--rollback` 不接受以 `.partial` 结尾的目录：那是没有复制完的备份。
- 2026-12-08（B 批）起的版本要求镜像里有 `iptables` 和账号 `docker-tun-core`，`upgrade.sh` 带不进去：它的隔离测试用的是容器原来的镜像，镜像里没有它们时 `docker-cycle.sh` 一开始就拒绝并说明，现有容器不受影响。这时按「重建镜像」先准备、再重建。

原地升级只改容器写层。以后用 `docwork.sh` 或 `docker run` 从旧镜像新建容器时会回到旧文件，所以之后还应按下一节重建一次镜像。2026-11-30（`65bc880`）之前构建的镜像没有 `HEALTHCHECK`，从这种镜像来的容器要重建之后才有。

### 重建镜像

`rebuild.sh` 在 Docker 宿主机上以运行中的容器为基底重建镜像，再换成用新镜像建的容器。写层里的软件、账号和密码、SSH 主机密钥，以及容器自己的 sing-box 核心和配置都保留；入口、策略、配置读取和诊断换成本目录的版本。不要直接在本目录执行 `docker build`，那会把镜像里的上游改回仓库模板的地址。

2026-12-08（B 批）起，镜像里要有 `iptables` 和核心的专用账号 `docker-tun-core`（UID、GID 990）。`rebuild.sh` 以现有容器为基底，并要求新镜像的软件包和账号与现有容器一致，所以要先把它们装进现有容器（经 TUN 下载），再运行 `rebuild.sh`；在它运行期间才装，它会在替换之前停下。第一次用这一版重建之前，在宿主机执行一次：

```bash
docker exec -u 0 my-vscode-sandbox sh -ec '
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends iptables
update-alternatives --set iptables /usr/sbin/iptables-legacy
update-alternatives --set ip6tables /usr/sbin/ip6tables-legacy
getent group docker-tun-core >/dev/null || groupadd --system --gid 990 docker-tun-core
getent passwd docker-tun-core >/dev/null ||
  useradd --system --uid 990 --gid 990 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin docker-tun-core
test -x /usr/sbin/iptables-legacy-save
test -x /usr/sbin/iptables-legacy-restore
test "$(id -u docker-tun-core)" = 990
test "$(id -g docker-tun-core)" = 990
test "$(getent passwd 990 | cut -d: -f1)" = docker-tun-core
test "$(getent group 990 | cut -d: -f1)" = docker-tun-core
id docker-tun-core'
```

最后应显示 `uid=990(docker-tun-core) gid=990(docker-tun-core) groups=990(docker-tun-core)`。Ubuntu 22.04 装好后 `iptables` 默认指向 nft 版本，它看不到这两条链，而且在容器里一用就可能触发宿主内核加载 `nf_tables`，所以两条 `update-alternatives` 把 `iptables`、`ip6tables` 改指 legacy（[SSH 基础镜像](Dockerfile.ssh-base)同样如此）；方案自己的脚本一律写 `/usr/sbin/iptables-legacy*` 的完整路径，不受它影响。UID 或 GID 990 已被别的账号占用时 `groupadd` 或 `useradd` 报错：入口、诊断和测试都按 990 核对，不能换别的号，要先把占用的账号挪开。确认这一行无误再运行 `rebuild.sh`：没有准备就重建时，它要等暂停容器做完快照（加 `--flatten` 时还有压平）之后，才在构建的检查一步停下并说明，现有容器不受影响。

替换时现有容器要停下，里面的 SSH 和 VS Code 会话都会断开。请在宿主机上开一个 tmux 会话运行（screen 也可以），终端断开不影响脚本，之后 `tmux attach -t rebuild` 回来看结果：

```bash
tmux new -s rebuild
cd ~/vpsinit/WIKI/DOCKER_TUN && bash rebuild.sh --check
```

通过之后：

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN && bash rebuild.sh
```

脚本依次：

1. 检查现有容器在运行并通过 `docker-tun-status`，本目录的 `config.py` 接受容器里的 sing-box 配置，Docker 数据目录所在的盘剩余空间够用（写层大小加 2 GiB），镜像层数加上这次新增的 7 层不超过 124（超过时要求加 `--flatten`）；列出本目录哪些部署文件与容器里的不同。Docker 的层数上限是 125，在 125 层的镜像上连 `docker commit` 都做不了，所以新镜像最多留 124 层；现有镜像已经到了 125 层时脚本直接拒绝，只能手工处理：停下容器，`docker export` 再 `docker import` 成单层镜像，按「迁移已有开发容器」以它为 `BASE_IMAGE` 构建，再按「替换原容器」替换。`docker commit` 只带过去 `security.capability` 这一种扩展属性：家目录以外有文件或目录带 ACL 时脚本拒绝，因为它们可能是给同事开的权限，换了容器会悄悄没掉。处理办法（在容器里）：`sudo apt-get install acl`；`sudo getfacl -p -R 路径… > ~/acl-backup.txt` 记下（家目录不随容器替换）；`sudo setfacl -b -R 路径…` 去掉；重建之后 `sudo setfacl --restore=$HOME/acl-backup.txt` 加回。以后每次重建之前都要这样去掉。只有 `/var/log/journal`、`/run/log/journal` 及其下的 ACL 只列出、不拒绝：它们是每次升级 systemd 时 `systemd-tmpfiles` 按 `tmpfiles.d/systemd.conf` 加的，容器里不跑 journald，用不上，下次升级 systemd 会再加上（容器里有待装的 systemd 更新）。带其他扩展属性的也只列出来（最多 20 个），新镜像里不会有它们。
2. 用 `docker commit` 给容器写层拍快照。这期间容器暂停，会话卡住，写层越大越久（几 GB 约一分钟），快照完成后继续。这时按 Ctrl-C，脚本也要等快照做完才停，然后把快照删掉。
3. 按 `Dockerfile` 构建，装上本目录的文件和从容器里取出的核心与配置。核对两件事：新镜像里的部署文件与本目录一致；核心（用了 `--core` 时除外）、SSH 主机密钥、账号、sudo、sshd 配置、计划任务和软件包与现有容器一致。然后在隔离容器里运行 `tests/docker-cycle.sh`（约一分钟）。
4. 按现有容器的端口、挂载、网络、DNS、设备、sysctl、主机名、日志等设置新建容器 `my-vscode-sandbox-new`（不启动），逐项比对两者的设置，只许镜像、名字和重启策略不同。`--check` 到此为止：删掉这个容器和临时镜像，现有容器和镜像标签都不动。
5. 列出快照之后现有容器在家目录以外改过的文件，只记下来（这些改动不会进新容器）。清单截至列出的那一刻，此后到容器停下之间（通常几秒）的改动不在里面。清单在替换之前就存进 `~/docker-tun-backup/旧容器名.changed`（写入磁盘并当场打印路径，日志里也有），替换中途被 `kill -9` 或断电打断也不会丢；替换没有完成时（失败、Ctrl-C、终端断开）删掉，被 `kill -9` 或断电打断时留着，以那次运行的时间命名。然后，作为替换前的最后一步，再读一遍现有容器的 SSH 主机密钥、账号、sudo、sshd 配置、计划任务、软件包、代理配置和核心（用了 `--core` 时不比核心），快照之后有人改过就停下（现有容器不受影响，再运行一次即可）。
6. 停下现有容器、启动新容器。新容器通过 `docker-tun-status` 才交接。检查最多试 15 次，间隔 2 秒，过了 90 秒不再开始新的一次；联网探测都超时时，一次检查本身就要二十秒左右，所以旧容器最多停两分钟左右。交接的顺序：先把旧容器的重启策略设为 `no`，再把旧容器改名为 `my-vscode-sandbox-时间`（UTC，形如 `20261207T150102Z`）、新容器改名为 `my-vscode-sandbox`，最后给新容器设上原来的重启策略。这样任何时刻至多一个容器的重启策略不是 `no`，交接中途哪一步被 `kill -9` 打断，都不会有两个容器随 Docker 一起启动（最坏是两个都不自动启动，下次运行时脚本会指出重启策略不对）。旧容器停着保留。之后 `ubuntu22-dev-env-tun:checked` 才改指新镜像。

新容器没通过验收，或者之前任何一步失败、被中断（Ctrl-C、终端断开、`kill`）时，旧容器始终保留着名字和重启策略，脚本把它重新启动；交接时尝试启动过的新容器（包括没能启动的）停下并改名为 `my-vscode-sandbox-failed-时间` 留作诊断，还没尝试启动的直接删掉。最后按 Docker 报告的实际状态说明结果，没能完全换回时给出要执行的命令；这些说明在终端已经断开时也会写进日志。替换期间每次 `docker` 调用都在自己的会话里运行，中断要等正在进行的那一次做完才生效，不会让 Docker 做了一半；Ctrl-Z 不起作用。新容器通过验收之后的交接只要片刻，这时不再理会中断。返回 0 才表示已经换成新容器。

成功时先说快照之后旧容器在家目录以外改过几个文件：这些改动不在新容器里，清单存为 `~/docker-tun-backup/旧容器名.changed`，不计 `/tmp`、`/var/tmp`、`/run`、`/var/log`、`/var/cache`，并写明清单截至什么时候。列不出来时明说“没能列出”；`find` 中途报错时注明清单可能不全，什么也没找到时说“可能有漏掉的”，都不会说成“没有改过”；清单存不进去时直接打印前 200 项。最后一行是换回旧容器的命令（见[回滚](#回滚)）；它前面一行是确认不再需要旧容器之后删掉它的命令，不要弄混。每次运行的完整输出都另记在 `~/docker-tun-backup/my-vscode-sandbox-rebuild-时间.log`。

- `--flatten` 把快照压成单层（`docker export` 再 `docker import`），清空 `/tmp` 和 apt 缓存，适合写层反复叠加、`/tmp` 占了大量空间的时候。多花几分钟，空间检查多算一份镜像大小。`ENV`、`LABEL`、`WORKDIR`、`USER`、`EXPOSE`、`VOLUME` 照原样带过去；容器设了 `StopSignal` 或 `OnBuild` 时拒绝，改用不压平的重建。
- `--core 文件` 换用另一个 sing-box 核心，见「更新 sing-box 核心」。
- 新容器保留原来的主机名（建容器时没指定的，Docker 取的是容器 ID 的前 12 位，也照样保留）、命令行参数、`--init` 和停止超时。现在的主机名 `2bb3cd8060b9` 就是这样来的：替换之后，在宿主机的 `docker` 命令里请写名字 `my-vscode-sandbox`，写 `2bb3cd8060b9` 会指到停着的旧容器。脚本成功时也会提示这一点。
- 新镜像的层数加上下次重建的 7 层会超过 124 时，成功的结尾提示下次加 `--flatten`。
- 容器用了 `--mount`、匿名卷、多个网络或固定 IP 时，脚本在快照之前拒绝，这样的容器按「替换原容器」手工处理。
- 宿主机要有 util-linux 的 `flock` 和 `setsid`、Python 3.6 以上。与 `upgrade.sh` 共用一把锁，两者不会同时运行。
- 终端经这个容器连到宿主机（`SSH_CONNECTION` 的来源是容器的地址）又不在 tmux、screen 里时，脚本拒绝替换：这个终端在替换时必然断开，脚本会因此换回原来的容器。经 `sudo` 运行时 `SSH_CONNECTION` 被去掉，改用 `who -m` 记下的登录来源判断；`sudo` 也去掉了 `TMUX`、`STY`，这时只提示“看不出是否在 tmux 里”。不在 tmux、screen 里的其他终端只给提示。
- 被 `kill -9` 或断电打断之后，下次运行时：停着的 `my-vscode-sandbox-new` 只在它是重建建的（镜像为 `:candidate` 或 `rebuild-check-时间`）而且从没启动过时自动删掉，否则拒绝并说明，因为它可能替 `my-vscode-sandbox` 服务过；这时也说明 `my-vscode-sandbox` 是否停着、重启策略是不是 `always`，并给出恢复的命令。在运行的，它占着端口，可能已经替 `my-vscode-sandbox` 服务过，脚本拒绝并给出保留它（在验收通过之后被打断时，交接记录已经写下，旧容器改名为被打断那次运行给它定的 `my-vscode-sandbox-时间`，与交接记录和改动清单同名；在验收中被打断时还没有交接记录，改名用这次运行的时间，被打断那次的改动清单仍以那次的时间命名，在 `~/docker-tun-backup` 里；沿用 `my-vscode-sandbox` 现在的重启策略，`no` 时设为 `always`）或删掉它的命令；`my-vscode-sandbox` 已经不存在时（在两次改名之间被打断），按交接记录点名原来的容器，给出把它改回 `my-vscode-sandbox` 并启动的命令。`my-vscode-sandbox` 停着、重启策略为 `no`、是重建或 `docwork.sh` 建的容器（镜像为 `:candidate` 或 `:checked`），而 `:checked` 没有指向它的镜像时，多半是交接在它接过名字之后、设上重启策略之前被打断（改指 `:checked` 是交接的最后一步），脚本给出补完交接的命令（设策略、启动、等 `docker-tun-status` 通过、改指 `:checked`），不必再重建；重启策略本来就是 `no` 的容器停着时，`:checked` 指向它的镜像，不会被误认。`my-vscode-sandbox` 不存在或没有运行、而以前重建留下的容器在运行时（换回在验收中或两次改名之间被 `kill -9` 打断会这样，它占着端口，可能在服务），普通运行和 `--check` 都拒绝并点名它，列出它退下以来在家目录以外改过的文件（`my-vscode-sandbox` 里没有，清单存为 `~/docker-tun-backup/它的名字.ran.changed`），给出两条路：用 `--rollback` 换上它（照常验收；名字下没有容器时直接接过名字），或者先停下它，再启动 `my-vscode-sandbox`；`my-vscode-sandbox` 不存在时，后一条按交接记录点名被打断的换回换下的容器，用 `--rollback` 换回它。以前重建留下的、停着的容器启动时间晚于名字里的时间时（它退下之后又运行过：换回没通过验收或被打断，或者有人启动过它），每次运行都提醒：那时它在家目录以外的改动只在它里面。被打断的运行留下的 `my-vscode-sandbox-flat-时间` 容器和 `ubuntu22-dev-env-tun:rebuild-base-时间`、`rebuild-flat-时间`、`rebuild-check-时间` 标签也一并删掉，并逐个说明。以前重建留下的 `my-vscode-sandbox-时间`、`my-vscode-sandbox-failed-时间` 容器的重启策略不是 `no` 时（例如手工改过），每次运行都会提醒，因为 Docker 服务或宿主重启时它可能和 `my-vscode-sandbox` 一起启动、争用端口：`always` 的容器即使是手工停下的也会启动；`unless-stopped` 的要看停下前是否在运行；`on-failure` 的看退出码。交接按上面第 6 步的顺序进行，任何时刻至多一个容器的重启策略不是 `no`。

### 验证路由与连通性

```bash
docker logs --tail 50 my-vscode-sandbox
docker exec my-vscode-sandbox docker-tun-status
docker exec my-vscode-sandbox docker-tun-status --udp
docker exec my-vscode-sandbox ip -4 route get 8.8.8.8
docker exec my-vscode-sandbox ip -4 route get 192.168.5.34
docker exec my-vscode-sandbox ip -4 route get 10.0.0.1
docker exec my-vscode-sandbox ip -4 route get 172.18.0.1
docker exec my-vscode-sandbox getent ahostsv4 example.com
docker exec my-vscode-sandbox curl --disable --proxy '' --noproxy '*' -4fsS --max-time 20 https://api.ipify.org
```

公网路由应显示 `dev sing-tun0`。SOCKS5 出口和私网测试地址应使用原路由，在默认 bridge 上显示 `dev eth0`。路由查询只检查选路。连通性请用实际可达的局域网服务或原 SSH 账号连接宿主机的 `16798`，并测试需要的 UDP 应用。已有的应用代理环境变量可以从使用 TUN 的 shell 中移除，应用便会直接建立由 TUN 接管的连接。

`docker-tun-status` 每项输出一行：

- `[PASS]` 通过，`[FAIL]` 异常。
- `[WARN]` 值得知道但不算失败：默认 DNS 是局域网地址（域名不经代理）、由 Docker 内置 DNS `127.0.0.11` 或本地解析器代查（上游路径未知）；入口版本较旧，没有记录核心进程或加载的配置；核心没在运行，无从核对它加载的配置；配置含自定义 DoH 参数（如 `headers`、DoH 服务器 `tls` 里或顶层 `certificate` 里的自定义 CA）或 `dns.rules` 而只探测到可复现阶段或默认端点、读不出核心的 DoH 服务器只验证了 SOCKS5 握手，或者到上游的路由不对、没有探测；`--udp` 看到的出口与 HTTPS 出口不同或无法比较；以普通用户运行时读不了 iptables 规则，「出站过滤」没有核对。
- 返回 0 表示没有异常，1 表示检查发现异常，2 表示参数、依赖或配置错误。

几项输出的读法：

- 「公网路由」失败时说明是哪一种：`被拒（内核：No route to host）` 是表 `2022` 只剩拒绝路由（核心没挂上 TUN），没绑定网卡的连接不会直连，强绑网卡的看「出站过滤」是否通过；`会从 eth0 直连` 才是防护缺失。
- 「出站过滤」核对 `OUTPUT`、`FORWARD` 的第一条是不是跳到本方案的链，链里是不是恰好那几条规则（多一条、少一条、换了顺序都算失败）。改了上游或 TUN 而核心还没重启时它和「策略规则与防直连路由」一起失败，入口在核心下次启动前按新配置重装。启动前只为未占用的 TUN 名预留出口；已有同名接口（含其他 TUN/TAP）会被拒绝。运行时核对接口类型、链路类型和表 2022 的 TUN 路由。只有 root 读得出 iptables 规则，普通用户运行时这一项为 `[WARN]`。自己看规则用 `docker exec my-vscode-sandbox iptables-legacy-save -t filter`：`iptables-legacy -S` 要拿 `/run/xtables.lock`，赶上入口正在装链时不加 `-w 5` 会直接失败；`iptables`、`iptables-save` 没改指 legacy 时是 nft 版本，看不到这两条链，只提示有 legacy 的表，还可能触发宿主内核加载 `nf_tables`。
- 「SOCKS5 上游转发」不经核心，直接问上游要核心最先需要的东西：握手、`CONNECT` 到配置里的 DoH 服务器、按它的名称校验证书、一次与核心相同的 DoH 查询（`POST`，请求体为 `application/dns-message`；核心 1.14.4 即使配置写了 `method: GET` 也发 `POST`），总时限为 `--timeout`。失败时指出是哪一步：连不上（上游没运行或机器睡眠）、拒绝代理（节点不可用）、TLS 失败或证书不对、DoH 没有应答。遇到探针无法原样复现的自定义项（如自定义 HTTP `headers`；自定义 CA 证书或证书库，无论写在 DoH 服务器的 `tls` 里还是顶层 `certificate` 里，因为探针只认 Debian 的 CA 包，即核心默认的 `system` 库；或者可能把域名分给其他端点的 `dns.rules`），只探测到可复现的那一步（自定义证书时到 `CONNECT` 为止，TLS 没有验证），报告实际测了哪个端点并降为 `[WARN]`。核心加载的配置与磁盘上的不同时，这一项按磁盘上的配置探测，并注明这一点。
- 只有在能确认直接探测与核心查询使用的是同一端点和请求参数（即这一项为 `[PASS]`），且「核心进程」「核心配置」「出站过滤」也都是 `[PASS]`（入口较旧、没有记录，或者以普通用户运行，而为 `[WARN]` 时不算确认；丢弃 TUN 流量的过滤也会让 DNS 失败）、TUN 和规则也完好，而「DNS 应答」失败时，那一行才会注明问题在核心或它的 DNS 接管：核心进程还在时入口不会重启它，以 root 执行 `kill "$(pidof sing-box)"` 即可让入口重启核心。
- 「核心进程」失败时说明核心为什么没在运行（配置读不出或冲突、`sing-box check` 没通过、TUN 没建好、挂接路由后核对不通过、运行中退出）、连续失败了几次、大约多久后再启动；详情在宿主上的 `docker logs`。

`--private 10.20.0.1` 换一个私网测试地址，`--timeout 8` 设置每项联网检查的时限。`--udp` 把 STUN 域名解析、发送和接收纳入同一个 `--timeout` 单调时钟期限，核对事务 ID 并报告服务端看到的出口地址，再单独向 `https://api.ipify.org` 要一次 HTTPS 出口，两者不同时给出 `[WARN]`；上游不支持 UDP ASSOCIATE 时只有这一项会失败，因为 DNS 走 TCP 上的 DoH。`--local` 只检查本机状态，不发任何网络请求。公网 `ping` 不通是预期的（核心拒绝 ICMP），验证连通性请用 HTTPS 或 `docker-tun-status`；局域网 `ping` 照常。

用新版 `Dockerfile` 构建的镜像带 `HEALTHCHECK`，每 60 秒以 `--local` 检查一次。规则或拒绝路由被改动、出站过滤缺失或被改动、TUN 消失、出现 IPv6 地址、核心没有在运行、不是以 `docker-tun-core` 运行或权限超出预期、配置或核心二进制改过而没有重启、部署文件能被普通用户改写或成了符号链接、22 端口没有 root 在监听，`docker ps` 都会显示 `unhealthy`。Docker 本身不会因此重启容器；装了 autoheal 之类的工具时它们会重启，请把这个容器排除在外。

### 测试

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN
for t in policy status entrypoint install upgrade rebuild; do python3 -B tests/test_$t.py; done
bash tests/docker-cycle.sh ubuntu22-dev-env-tun:candidate
```

前六个文件离线运行，不需要 root、Docker 或网络，但要 Python 3.9 或更新（宿主机较旧时在容器里运行）。`test_policy.py` 断言规则的顺序和内容，包括在任意一步中断、换了上游之后重跑必然补全；出站过滤的两条链从各种现状（缺链、缺跳转、跳转排在别人的规则后面或有两条、链里多了规则、换了上游或 TUN、带选择器的跳转、跨行的扩展备注、名字只是像本方案的链，例如含引号、控制字符或不换行空格）一次补全，别人的规则原样保留，完好时不再写入；启动前配置的接口名已被占用时不为它设置出站例外；`iptables-legacy-save` 的输出读不懂（重复声明的链、没声明过的链里的规则）时算失败；`iptables` 缺失、没有权限、出错、超时、装上后核对不对或抛出别的异常时，`prepare` 照常返回，只在日志里报告（`iptables-legacy-restore` 报错的那一行原样引出）；它报错而规则其实已经提交时（提交后计数器回填失败、提交后才超时被杀），以再核对的结果为准；`test_entrypoint.py` 用替身程序运行真实的入口脚本，包括核心不持有入口的任何描述符；`test_install.py`、`test_upgrade.py` 用替身 `docker` 演练两个宿主脚本（宿主缺 `ip_tables`，或普通 Docker 下设备权限位不允许 990:990 读写时，`install.sh` 在构建前退出；检测到用户映射时推迟到实际启动验证），后者还让每一次 `docker` 调用依次失败或被中断，核对容器最后的文件与脚本自己的报告一致；`test_rebuild.py` 同样演练 `rebuild.sh`，让每一次调用依次失败、做完了却报失败（客户端放弃而 Docker 照做）或被中断，核对结果要么已经换成新容器、要么一切照旧，结尾的说明与 Docker 的实际状态一致，换回本身出错时打印的命令能补全；交接的每一步被 `kill -9` 打断时，至多一个容器会随 Docker 启动；名字下没有容器时的换回，每一步失败或被中断之后，按打印的命令或再运行一次都能补全。另外单独核对：Ctrl-C 正赶上新容器启动、快照、压平时的导入或交接中某次调用的中途，整个终端收到 Ctrl-C，终端断开（用伪终端），Ctrl-Z，客户端放弃了的停止还在进行；以及遗留容器和标签的清理，ACL 的拒绝范围与上千条时的输出，层数在 124 和 125 处的边界（替身照 Docker 拒绝在 125 层的镜像上再 commit），主机名提示，验收的总时限。改动清单单独核对，替身也按改动时间列出：起点与截止时间、列的同时有人改账号时替换前停下、输出被截断、`find` 报错又什么也没找到、清单存不进去时直接打印，换回时现在的容器是之后才重建的就不列；换回的起点在上次换回没成功、没有记录、旧容器退下后又启动过时都不会说错；交接中途被 `kill -9` 时，清单和（验收通过后的）退下时刻都已存盘。还核对了：另一个保留的容器在运行时换回什么都不改，普通运行和 `--check` 也点名它，给出的两条路照做都能走通；验收中的旧容器不会随 Docker 启动；交接在最后几步被打断后给出的补完命令照做能完成，重启策略本来就是 `no` 时不会误报；换回在名字换手之后被打断时，重跑同一条命令给出的补完命令照做能完成；现在的容器本来就停着、被换上的容器退下后又运行过时，记录取较早的时刻；来回换回时会指出以前的清单。`docker-cycle.sh` 必须在 Docker 宿主机上运行：它在一次性容器的独立命名空间里杀掉 sing-box，核对公网对 root 和普通用户、TCP 和 UDP 都被拒绝，并用删掉规则或拒绝路由的对照确认这些断言会失败，再检查原地恢复，核心起不来、配置写坏时 SSH 仍在且修好就恢复，sshd 配置写坏后重载时核心和入口不受影响、修好后 SSH 自动恢复，以及同一命名空间内的再次启动。它还核对：核心以 UID、GID 990 运行，没有附加组，新版入口的五组能力都恰好是 `NET_ADMIN`（`0x1000`）；分别移除 OUTPUT 和 FORWARD 的专用跳转，验证诊断准确点名缺失项，恢复后重新核对两条链。该项检查规则结构、故障报告及恢复；真实报文的丢弃效果须在独占测试网络中另验。sshd 配置写坏后经过入口的至少一次重试（13 秒）仍然关着，再修好；核心的标准输入（fd 0）就是校验过的那份 `0600` 配置快照本身（核心是别的 UID，没有 `CAP_SYS_PTRACE` 的 root 读不了它的 fd，测试以核心账号的文件系统身份去读，同时核对核心可转储；一次性容器的能力与正式容器相同），而不是内容相同的原配置文件，`SIGHUP` 之后核心、TUN 和转发路由都不变；TUN 上的 UDP 53 和 TCP 53 查询均由核心接管应答，发往 8443 的同样查询不被接管；公网 ICMP 回显没有应答，并以去掉 ICMP 拒绝规则、手工启动的同一核心作对照（对照里应当收到核心伪造的应答）；`/run/docker-tun.state` 与真实进程一致，核心起不来时记下失败的一步；诊断在断网时写的是被拒，删掉规则或拒绝路由后写的是会直连。第二个参数可以是一个目录，其中的文件会替换镜像里对应的文件。镜像里没有 `iptables` 或账号 `docker-tun-core`，或者宿主内核没有加载 `ip_tables` 时，它一开始就拒绝并说明。

### 验收记录

| 项目 | 证据 | 日期与版本 |
| --- | --- | --- |
| 隔离容器循环测试（旧版：SSH 启动、选路、核心被杀后公网被拒、再次启动） | 宿主机运行通过，镜像 `e585bb83bd8f` | 2026-11-29，`76ae998` |
| 现有开发容器重启后 `docker-tun-status` 7 项通过：`sing-tun0` 地址 `172.31.255.1/30`，公网和默认 DNS `8.8.8.8` 走表 `2022`，上游 `192.168.5.34:4066` 和 `192.168.1.1` 走 `eth0`，DNS 有 A 记录，HTTPS 返回 `200` | 宿主机运行通过。入口和诊断装在容器写层 | 2026-11-29，`76ae998` |
| 新版 `docker-cycle.sh`：核心被杀、起不来、配置写坏、子网冲突时 SSH 仍在、公网被拒，修好后原地恢复，含反例对照 | 宿主机运行通过两次（`upgrade.sh --check` 和正式升级各一次），用现有容器的首版镜像换上新文件 | 2026-11-30 |
| `upgrade.sh` 升级现有开发容器 | 宿主机运行通过，备份 `my-vscode-sandbox-20261130T133228Z`；升级后容器里四个文件与仓库逐字节相同、属主为 root | 2026-11-30 |
| 升级后的 `docker-tun-status` 12 项及 `--udp` 全部 `[PASS]`，没有 `[WARN]`；核心只有 `NET_ADMIN`、`NET_RAW`，`NoNewPrivs` 为 1 | 在容器里以普通用户只读运行通过 | 2026-11-30 |
| 上述代码和 `install.sh`、`config.py` 的离线测试 | 全部通过，另把入口、`policy.py`、`status.py`、`upgrade.sh`、`install.sh` 逐处改坏（35、43、40、88、31 种），每一种都有测试失败 | 2026-11-30 |
| 「重建镜像」命令：以现有容器快照为基底构建，`docker-cycle.sh` 通过后打 `:checked` | 宿主机运行通过，镜像 `6bb4549a5952` | 2026-11-30，`65bc880` |
| 换用压平后的新镜像 `1cc90785dca2`（5.49 GB）重建容器 `2bb3cd8060b9`：`docker ps` 持续显示 `healthy`，`docker-tun-status` 12 项及 `--udp` 全部 `[PASS]`，5 项 `--fingerprint` 与 `bin/sing-box` 同仓库一致，`sing-box` 仅保留 `NET_ADMIN`、`NET_RAW`（`0x3000`）且 `NoNewPrivs=1`，HTTPS 与 STUN UDP 出口一致，发往 `8.8.8.8` 与保留地址 `198.51.100.53` 的 TCP/UDP 53 均由核心本地接管应答，公网 `ping` 被拒，5 个接口 `disable_ipv6=1` 且 IPv6 外连报 `EADDRNOTAVAIL`，5 套离线测试在容器内全过，`/tmp` 从 5.2 GB 降到不足 1 MB，SSH 主机密钥保留 | 宿主机 `docker ps`、`docker images`，其余在新容器里以普通用户只读核对 | 2026-11-30 |
| 新容器连续稳定运行 2 天 17 小时，核心未重启、`sing-tun0` 零错误零丢包；`docker-tun-status` 12 项与 `--udp` 全部通过；普通用户以 `IP_PKTINFO`、`IP_UNICAST_IF`、`ping -I eth0` 三种方式强绑 `eth0` 发公网包，内核在网桥触发公网 ARP 后无人应答、邻居项置为 `FAILED`、包未发出 | 在容器内只读运行与实测 | 2026-12-03 |
| A 批（从 WSL、VPS 借鉴）：sshd 原地监管（配置写坏或 sshd 退出不再结束容器）、配置白名单、「SSH 服务」检查、部署文件不经符号链接、核心二进制摘要 | 离线测试全部通过：策略 20 个、诊断 19 个、入口 24 个；入口测试在 3 倍 CPU 负载下连跑 5 遍无失败；新逻辑逐处改坏 38 种，每一种都有测试失败；两个独立审查者的 4 条发现和另一次复核的 2 条已修正。在本容器里以普通用户只读运行新诊断，全部通过 | 2026-12-03 |
| A 批用 `upgrade.sh` 部署到现有容器：`--check` 和正式升级各跑一遍 `docker-cycle.sh`（含新增的 sshd 阶段：配置写坏后重载，核心和入口不受影响，修好后 SSH 自动恢复），都通过；备份 `my-vscode-sandbox-20261203T115510Z`。升级后四个文件与仓库相同，`docker-tun-status` 13 项及 `--udp` 全部 `[PASS]`，加载记录含核心二进制摘要 | 宿主机运行通过，其余在容器里以普通用户只读核对 | 2026-12-03 |
| 「换上游」命令、宿主机上的 `--fingerprint` 比对、`upgrade.sh` 的自动放回和 `--rollback`、新版 `install.sh`、`HEALTHCHECK` 报 `unhealthy`、`rebuild.sh --rollback` 及重建失败自动换回 | **没有在宿主机上运行过** | — |
| 两处边界修正（2026-12-06 全量审查后）：`status.py` 的 SOCKS5 握手应答分段到达时循环读满 2 字节（原来单次 `recv(2)` 可能误报失败）；`entrypoint.sh` 先写 `/run/docker-tun.loaded.new` 再改名，`HEALTHCHECK` 并发读取不会读到截断的空记录 | 离线测试全部通过：策略 20、诊断 20（新增分段应答 1 项）、入口 24、安装 13、升级 40；`bash -n` 通过。当时没有部署；2026-12-07 随 C 批一起用 `upgrade.sh` 部署（见 12 月 7 日宿主升级记录） | 2026-12-06，仓库 |
| C 批（2026-12-07，从 WSL、VPS 借鉴）：`status.py` 的「SOCKS5 上游转发」分步探测（握手、`CONNECT`、TLS、DoH，遇到自定义 DoH 参数或 `dns.rules` 时报告实测端点并降为 `[WARN]`）、被拒与直连分开说、「核心进程」与 `/run/docker-tun.state`、确认同端点同参数且核心在运行时 DNS 应答失败才提示重启核心、`--udp` 限时解析并比较 UDP 与 HTTPS 出口；`config.py` 要求 TUN 入站 TCP/UDP 53 均无条件接管、ICMP 拒绝规则不带条件且排在前面、`--copy-to` 经 `mkstemp` 以 `0600` 一次写出快照；入口经标准输入把快照交给核心，补建默认主机密钥报错去重后仍由 `sshd -t` 判断现有密钥能否服务；`upgrade.sh` 提醒非 `always` 重启策略、拒绝放回 `.partial`、`--check` 在文件相同时仍跑循环测试；`docker-cycle.sh` 增加 `0600` 快照、TCP/UDP 53 接管、状态记录及 ICMP 对照断言 | 离线测试全部通过：策略 27、诊断 45、入口 32、安装 13、升级 43；新逻辑逐处改坏 87 种，86 种有测试失败，剩下 1 种与原代码等价；五块独立审查与第二轮复核确认的问题均已修正。在本容器里以普通用户只读运行新 `status.py`（`--local`、默认及 `--udp` 均返回 0）：除「核心进程」因当时的入口（A 批）没有状态文件而 `[WARN]` 外全部 `[PASS]`，上游转发 0.78–0.86 秒，UDP 与 HTTPS 出口一致；`status.core_process` 对当时的核心（PID 72）判断正确。新的 `docker-cycle.sh` 断言（含 TCP/UDP 53 接管与 ICMP 对照）当时还没在宿主机运行；之后的 `--check` 与正式升级见 12 月 7 日宿主升级记录 | 2026-12-07，仓库 |
| 第三轮复核的四处修正（2026-12-07）：「SOCKS5 上游转发」按核心的方式以 `POST` 发 DoH 查询（原为 `GET`，只收 `POST` 的上游会被误报失败），`method` 不再算自定义项；顶层 `certificate`（核心的全局信任库）非默认时只探测到 `CONNECT` 并降为 `[WARN]`；`config.py` 分开缺省、`[]`、`null` 与 `0`，接管 DNS 的规则必须由 `port` 写明 53，任何 `hijack-dns` 都必须只用 `port` 列出端口（不带与它取并集的 `port_range`、`rule_set`）且不取反，排在接管规则前、带这两项的规则按可能接走 53 处理；「核心进程」或「核心配置」为 `[WARN]` 时不再提示重启核心；`docker-cycle.sh` 增加 8443 不被接管的反向断言 | 先在本容器的回环上用仓库的 sing-box 1.14.4 实测（不建 TUN、不改路由）：DoH 一律 `POST /dns-query`、`application/dns-message`，配置 `method: GET` 也一样；`port` 缺省或 `[]` 时 53 和 8443 都被接管，`0` 与 `[0]` 都不接管，`53` 与 `[53]` 只接管 53；`port` 与 `port_range` 或所引用规则集里的端口取并集，规则集不放宽 `network`，`port: 443` 的转发规则引用含 53 的规则集时会先于接管规则拿走 53 的查询；新拒绝的配置都能通过 `sing-box check`。离线测试全部通过：策略 28、诊断 46、入口 32、安装 13、升级 43，`bash -n` 与 Python 3.6 语法检查通过；新逻辑逐处改坏 25 种，24 种有测试失败，剩下 1 种与原代码等价。在本容器里以普通用户经现有上游运行新探针一次：`POST` 查询 0.79 秒得到应答，证书有效；容器现用的配置通过新的校验。部署与宿主机上的运行见 12 月 7 日宿主升级记录 | 2026-12-07，仓库 |
| 第三轮复核的追加修正（2026-12-07）：`config.py` 再拒绝五种能过 `sing-box check`、核心却与校验读法不同的配置——任何 `hijack-dns` 之前改写端口的 `route-options`（取代了第二轮“改写成 53 的可以放过”的口径，那个用例改为拒绝）、`port` 列表里的 `null` 和非整数、`dns_mode` 不是 `disabled`、不是小写 ASCII 的键、同一对象里重复的键 | 复核时派代理读 1.14.4 源码（提交 `c005f35`）并构造能骗过校验的配置，交上来的 16 份都能过 `sing-box check`。在本容器的回环上实测（不建 TUN、不改路由）：`route-options` 把 8443 改写成 53 后被接管为 DNS；`{"port": 8443, "action": "reject", "Action": "hijack-dns"}` 接走了 8443 而 53 没有；`sing-box format` 显示 `"Server"` 改掉了上游、重复的 `route` 对象被合并、列表里的 `null` 端口读成 0；非 ASCII 的键（开尔文符号 `K`、长 `s`）核心自己就拒绝，它只按 ASCII 不分大小写。`dns_mode` 一条只读了源码，没有建 TUN 实测。16 份配置现在都被 `config.py` 拒绝，`headers` 里的大写键、`$schema` 仍然放行，容器现用的配置通过新的校验。离线测试：策略 30、诊断 46、入口 32、安装 13、升级 43，`bash -n` 与 Python 3.6 语法检查通过；变异共 38 种（含上一行的 25 种），37 种有测试失败，剩下 1 种与原代码等价。部署与宿主机上的运行见 12 月 7 日宿主升级记录 | 2026-12-07，仓库 |
| 宿主机运行 `bash upgrade.sh --check`，带上 C 批和第三轮复核的全部修正；之后按日志复核补了三处测试与措辞，部署的四个文件没有再改 | 通过，现有容器没有改动。比对：`entrypoint.sh`、`status.py`、`config.py` 不同，`policy.py` 相同；现有容器（旧版诊断）13 项 `[PASS]`；隔离容器里的 `docker-cycle.sh` 全部通过，包括新加的“TUN 上的 UDP、TCP 53 被接管，8443 不被接管”和“公网 ICMP 无应答，有对照”。对照里，去掉拒绝规则的核心确实替公网地址应答了回显，WSL 上的实测在 Docker 里同样成立。日志逐行对到代码，没有意外的行：`TUNSETOFFLOAD: invalid argument` 是核心每次启动开 UDP 分段卸载失败（宿主内核 5.4 多半不支持），之后照常就绪；`reload service: decode config at stdin` 是 `SIGHUP` 那一步，设计如此；成对的 `kex_exchange_identification` 是测试读完 SSH 横幅就断开；发往 `203.0.113.7:8443` 的 `endpoint not connected` 说明 8443 的 TCP 作为普通流量交给了上游，正是“不被接管”；sshd 配置写坏那一步说成“端口被占？”，是「待办」里已有的低优先级问题。补的三处：`docker-cycle.sh` 直接核对核心的 fd 0 就是 `0600` 快照（原断言在入口误写成 `< "$config"` 时也会通过）；入口新加的“建不了 `/run/sshd`”分支补了单元测试；`upgrade.sh` 对 `unless-stopped`、`on-failure` 的重启提醒改为“不一定会自己启动”。离线测试：入口 33、策略 30、诊断 46、安装 13、升级 43；新加 5 个变异体都被测试抓到。新的 fd 0 断言当时只在本容器模拟过，正式升级时在宿主机通过（见下一行） | 2026-12-07 11:54–11:55 UTC，宿主机；复核与补充在仓库 |
| C 批与第三轮复核用 `upgrade.sh` 正式部署到现有容器，2026-12-06 的两处边界修正一并带进 | 宿主机运行通过。日志与上一行 `--check` 的除时间戳、端口、进程号和连接编号外逐行相同，只是结尾换成备份与替换两行：比对结果和升级前的旧版诊断（13 项 `[PASS]`）一样，隔离容器里的 `docker-cycle.sh` 再次全部通过；核心 fd 0 与 `0600` 快照是同一 inode 的新断言第一次在真实容器里运行，以 root 读受限核心的 fd 链接没有被拒。备份 `my-vscode-sandbox-20261207T140230Z` 里的四个文件与 `c88f87f`（A 批）相同，可见此前容器里一直是 A 批的文件。替换后容器在 14:02:31 UTC 重新启动，`upgrade.sh` 随即在容器里以 root（与 `HEALTHCHECK` 同一身份）跑默认诊断并通过；`docker ps` 在启动 17 秒时显示 `health: starting`，因为 `HEALTHCHECK` 每 60 秒才检查一次，第一次还没到，之后没有再看。从容器里能看到它每 60 秒左右以 root 运行一次 `--local`，结果只有宿主机看得到。在容器里以普通用户只读核对：四个文件与仓库逐字节相同，属主 root，权限 `0755`、`0755`、`0644`、`0644`；`docker-tun-status --local`（`HEALTHCHECK` 跑的就是它）11 项、默认 14 项、`--udp` 15 项全部 `[PASS]`；「核心进程」是 PID 67，只保留 `NET_ADMIN`、`NET_RAW`（`CapEff`、`CapBnd` 均为 `0x3000`），`NoNewPrivs=1`；「SOCKS5 上游转发」0.79–0.82 秒；UDP 与 HTTPS 出口相同；`/run/docker-tun.json` 属 root、权限 `0600`；`/run/docker-tun.state` 记的 PID 就是真实核心；加载记录里配置和二进制的摘要与磁盘上一致。镜像没有重建（`:checked` 与 `:candidate` 仍是 `1cc90785dca2`），新文件只在容器写层 | 2026-12-07 14:01–14:02 UTC，宿主机；之后在容器里核对 |
| `rebuild.sh`（2026-12-07）：在宿主机一条命令重建镜像并替换容器。以现有容器的快照为基底构建（层数接近 Docker 上限时用 `--flatten` 压平），`docker-cycle.sh` 在隔离容器里通过才替换；替换先验收再交接，新容器的 `docker-tun-status` 不通过或运行被打断就换回原容器；旧容器停着保留，`--rollback` 换回；`--check` 只构建和测试，`--core` 同时换核心二进制 | 12 月 7 日的验证为离线测试；12 月 9 日的宿主机结果见下方 B 批记录。离线测试用假 `docker` 演练，重建 87 个测试全部通过，包括每一次 `docker` 调用失败、做完才报错、收到信号、`kill -9` 之后的结局，以及断电、手工启停和来回换回；策略 30、诊断 46、入口 33、安装 13、升级 43 也全部通过。把脚本逐处改坏 289 种，每种都有测试失败。七轮独立审查：第一轮 22 条发现，修了 16 处；第二轮从检查、测试与文档、中断与交接三个角度审查，确认的问题都已修正（主要是：换回清单的起点改用交接时记下的退下时刻；清单在替换前就存盘；残留的新容器在运行时也给出保留它的命令；单独换回前先看有没有别的容器占着端口；验收中的旧容器重启策略先改为 `no`）；第三轮复核这些修正，并在每一次 `docker` 调用之后打断、重放之后的各种运行，13 条都已修正（主要是：被打断后给出补完交接、补完换回的命令；退下时刻按容器实际停下或再次运行的时间取；普通运行和 `--check` 点名在运行的保留容器；来回换回时指出以前的清单）；第四轮从逐行代码、中断重放、打印的命令、交接记录与清单四个角度审查，确认 22 条、13 个原因，都已修正（主要是：换回本来就在运行的保留容器时，没通过验收不再把它停下；被打断的换回重跑同一条命令就补完；两次改名之间被打断时点名原来的容器和回去的命令；在运行或运行过的保留容器列出它退下以来的改动；交接记录分两步写下并记着接过名字的容器；清单从现在的容器最早从被换上的容器接过名字时列起；以前的清单只指出同一对容器之间的）；第五轮从逐行代码、中断序列与清单、打印的命令与文档三个角度审查，确认 10 条（2 条与别的角度重复），除一条外都已修正（主要是：补完换回之前先看有没有别的保留容器在运行；没通过验收时分清容器还在运行还是已经停下；重跑时分清是这次补完还是早已完成，并复述那次结尾对清单的说明；清单起点也看被换上的容器以前有没有从现在的容器接过名字）；第六轮只复核第五轮的改动，逐处对照并重放，确认 10 条（3 对重复），都已修正（主要是：保留容器退下后又运行过的改动，来回换几次都列出；以前的清单按它的起点决定是否指出；两次改名之间被打断的换回重跑失败时，也先说明换下的容器在哪里、怎样换回去；复述的说明不用会过时的名字和说法；中间跑过 `--check` 之后重跑被打断的换回，仍说明是补完；交接记录没写全时提示；清单没能存盘时，提示和清单一起放在结尾）；第七轮只复核第六轮的改动，逐处对照，并在打断后重放约 4000 次运行、跑 100 个随机序列，确认 4 条（1 条与别的角度重复），都已修正（补完被打断的换回时哪一步失败，也先说明换下的容器在哪里，再按实际状态给出还差的全部命令；被打断的换回由补完或单独换回完成时，同样把换下容器过时的记录改名，以后重跑最早那条命令说早已完成；以前的清单当时可能不全或没能存下时如实说明，并指出那次运行的日志）。没有改的两处：终端里标准输出和错误输出经两个 `tee` 转写，偶尔先后错开，最后几行可能出现在提示符之后；交接中途被打断后，用户自设的 `unless-stopped`、`on-failure` 重启策略按 `always` 恢复，补救命令见下面「回滚」一节 | 2026-12-08，仓库 |
| B 批（2026-12-09）：容器的 OUTPUT 与 FORWARD 专用过滤链、核心专用 UID/GID 990、sshd 早退诊断与 HTTPS 下载约束 | B 批离线验证：策略 42、诊断 48、入口 35、安装 16、升级 43、重建 87，共 271 项通过。84 种变异中 83 种被测试检出；余下 1 种在链已检查存在后以 setdefault 读取同一列表，与原实现等价。第一轮 23 条发现，21 条确认修复，1 条驳回，1 条记录在重建准备说明。第二轮复核后修正了同名接口预留、多行规则解析、设备权限及准备步骤；共享网桥上的主动探测改为规则缺失与恢复的审计对照。| 2026-12-09 |
| B 批宿主预检与重建 | 宿主在容器内准备了 `iptables-legacy` 和 UID/GID 990。`rebuild.sh --check` 构建临时镜像 `f3d9b12e848c`，正式重建构建镜像 `1cd53ebeadbe`。两次隔离测试均输出 `PASS`：核心以专用身份运行；分别移除 OUTPUT、FORWARD 跳转可检出，重启可恢复；sshd 配置写坏早退时直接记 `sshd rejects its configuration` 且跨重试保持关闭、修复后恢复；核心退出时公网连接被拒，局域网选路和 SSH 保留；TCP/UDP 53 接管及 8443 对照通过。新容器内的普通用户强绑 `eth0` 包级丢弃实测见下一行；卸下过滤链的反例对照与 root `SO_BINDTODEVICE` 的 TCP 超时仍待独占测试网络验证。 | 2026-12-09，宿主机 |
| B 批正式交接与新容器验收 | 新容器通过默认 `docker-tun-status`，接过名字 `my-vscode-sandbox`，`:checked` 指向 `1cd53ebeadbe`。旧容器 `my-vscode-sandbox-20261209T030813Z` 停止并保留。按脚本清单范围，03:08:18 至 03:09:39 UTC 未列出家目录以外的改动。宿主日志在 `~/docker-tun-backup/`，时间戳分别为 `20261209T030630Z` 和 `20261209T030813Z`。交接后在新容器内只读复核：5 项 `--fingerprint` 与仓库一致，4 个运行文件属主 `root:root`（`0755`、`0644`）；核心 `PID 79` 以 `docker-tun-core`（`Uid`、`Gid` 四项均为 `990`，`Groups` 为空，`NoNewPrivs=1`，五组能力均为 `0x3000`）运行；`sudo docker-tun-status --local` 12 项全部 `[PASS]`（含「出站过滤」），普通用户运行 `--local`、默认及 `--udp` 均返回 0（除「出站过滤」因读表权限为 `[WARN]` 外其余 11 / 14 / 15 项全部 `[PASS]`，DoH `POST` 0.80–1.08 秒，STUN UDP 出口与 HTTPS 出口相同）；普通用户对保留公网地址 `203.0.113.9:9` 强绑 `eth0` 执行 `IP_UNICAST_IF`、`IP_PKTINFO`（两次 UDP 发送均立即返回 `EPERM`）及 `ping -c 1 -W 1 -I eth0 203.0.113.9`（100% 丢包），`ip -4 neigh show to 203.0.113.9 dev eth0` 为空（对比 2026-12-03 无过滤链时发出 ARP 并留下 `FAILED`），`sudo iptables-legacy-save -t filter -c` 记下 `[3:150] -A docker-tun-egress -j DROP`（`33 + 33 + 84 = 150` 字节）。 | 2026-12-09，宿主机及容器只读复核 |
| B 批交接后宿主机复验 | `docker ps` 显示 `my-vscode-sandbox` 为 `healthy`。宿主机执行 `docker exec my-vscode-sandbox docker-tun-status --udp`，16 项全部 `[PASS]`。公网与默认 DNS 经 `sing-tun0`，私网与 SOCKS5 上游 `192.168.5.34:4066` 经 `eth0`。OUTPUT、FORWARD 过滤规则核对通过，DoH 有应答，HTTPS 返回 200，STUN 测得的 UDP 出口与 HTTPS 出口一致。 | 2026-12-09，宿主机 |
| B 批后原地升级：核心降权、TUN 表号校验 | `upgrade.sh --check` 与正式升级各通过一次隔离循环测试。替换完成后，正式容器的 `docker-tun-status --udp` 16 项全部 `[PASS]`。核心 PID 78、UID 990，仅有 `NET_ADMIN`，已设置 `no_new_privs`。公网经 TUN，上游与私网经 `eth0`，DoH、HTTPS 均正常，STUN 与 HTTPS 出口一致。容器内四个部署文件与仓库的 SHA-256 一致；用实际配置的内存副本显式设置 TUN 表号 2022，已部署的校验器拒绝该配置。升级前文件保存在 `~/docker-tun-backup/my-vscode-sandbox-20261209T034315Z`。本次变更写入当前容器，`:checked` 仍指向 B 批镜像 `1cd53ebeadbe`。 | 2026-12-09 03:43 UTC，宿主机与容器 |

以后再改入口时，在宿主机通过 `bash upgrade.sh --check` 之前，不要替换正在使用的容器。

已有容器要保留内部软件与配置重建时使用 [`rebuild.sh`](rebuild.sh)（先 `--check` 再正式运行）；现有容器已停止或需日常重启时直接 `docker start` / `docker restart my-vscode-sandbox`。本机的 `~/docwork.sh`（仓库副本 [`docwork.sh`](docwork.sh)）执行的是 `docker run`，仅在已有 `ubuntu22-dev-env-tun:checked` 镜像且 `my-vscode-sandbox` 名字空闲时用于新建容器（沿用 `16798:22` 和宿主家目录挂载；容器已存在且 `healthy` 时无需运行）。`:checked` 标签自 2026-12-09 正式交接起指向含 B 批的 `1cd53ebeadbe`。

### 已知限制

- 只接管 IPv4。`169.254.0.0/16` 等直连段和局域网 DNS 不经代理。
- 公网客户端连不进容器发布的端口。`eth0` 的 `rp_filter` 为 1（严格）：公网源地址的反向选路是 `sing-tun0`，核心停止时是 `unreachable`，都不是 `eth0`，入站包被内核丢弃。`ip route get 容器地址 from 8.8.8.8 iif eth0` 返回 `Invalid cross-device link`，换成局域网源地址则正常（2026-11-30，核心运行时）。放宽 `rp_filter` 后回复仍会进 TUN，到不了客户端。没有用真实公网客户端测过。
- 上一条不能当防火墙用：方案不设置、也不检查 `rp_filter`；宿主上的 `docker-proxy`、SNAT 或端口转发工具会把来源换成网桥或局域网地址，这样的连接进得来。
- 强绑 `eth0` 的选路不走默认网关，普通用户可把包指定到 `eth0`，但发不出去。2026-11-30 核对 `ip -4 route get 8.8.8.8 oif eth0` 返回 `dev eth0 src 172.17.0.2`、不带 `gateway`（`192.168.5.34 oif eth0` 则带 `via 172.17.0.1`），`SO_BINDTODEVICE("eth0")` 在普通用户下因缺少 `CAP_NET_RAW` 返回 `EPERM`。2026-12-03 在容器内以普通用户用 `IP_PKTINFO`、`IP_UNICAST_IF`、`ping -I eth0` 三种方式强绑 `eth0` 发公网包：内核均在网桥上为公网地址发送 ARP，默认网桥无人应答（容器内 `eth0` 的 `proxy_arp` 为 0，宿主网桥的设置没有直接读取），邻居项变为 `FAILED`，包没有发出。这原本依赖网络：换成 macvlan 网络时取决于局域网有没有设备代答 ARP，换成 ipvlan 的 L3 模式（不做 ARP）则会直接泄漏。2026-12-08（B 批）起由不依赖路由的出站过滤丢弃（UDP、ICMP 发送立即得到 `EPERM`，root 用 `SO_BINDTODEVICE` 的 TCP 连接挂起约 127 秒后超时，都不会发 ARP）。12 月 9 日宿主隔离测试验证了链结构及恢复，新容器内普通用户对 `203.0.113.9` 强绑 `eth0` 的 `IP_UNICAST_IF`、`IP_PKTINFO`（均立即返回 `EPERM`）与 `ping -I eth0` 实测不建邻居项且精确命中 `docker-tun-egress` 的 `DROP` 计数（`[3:150]`）；卸下过滤链的反例对照与 root `SO_BINDTODEVICE` 的 TCP 超时仍待独占测试网络验证。「出站过滤」失败时仍是上面的情形。
- 防直连有路由和出站过滤两层，都在容器自己的网络命名空间里。容器里有 root 权限的程序可以删掉它们；核心以 UID 990 运行，改不了属于 root 的文件，但为了配置 TUN 仍有 `NET_ADMIN`，同样改得了路由和 iptables。删改过的规则 `docker-tun-status` 和 `HEALTHCHECK`（以 root 运行）能发现，但只在 sing-box 下次启动前自动补回。「出站过滤」核对的是 `iptables-legacy-save` 打印的文本：删掉跳转、清空或改动链都看得出来，但有 `NET_ADMIN` 的进程可以绕开 `iptables` 命令，直接写进一张打印出来一模一样、匹配却不同的表（例如接口掩码打印成 `lo`，实际匹配 `eth0`），这种核对不出来。有 `NET_RAW` 的进程（例如 Docker 默认配置下的容器 root）还能用 `AF_PACKET` 套接字直接往 `eth0` 发帧，不经过路由也不经过 `OUTPUT`，什么都不留下，诊断发现不了；普通用户没有这条路（容器里只有 `ping` 带 `cap_net_raw`，它的包照样经过 `OUTPUT`）。
- 出站过滤要用宿主内核的 legacy iptables（`ip_tables`、`iptable_filter`）。内核没有编进这两个模块时（`sudo modprobe ip_tables` 报找不到模块），`install.sh` 在构建之前停下；已在运行的容器「出站过滤」失败，只剩路由一层。
- 入口只在核心进程退出时重启它。核心卡住但进程还在时（DNS 和 HTTPS 都失败），要手动 `kill`；完整的 `docker-tun-status` 在上游转发正常、DNS 应答失败时会提示这一点。`HEALTHCHECK` 只做本机检查，发现不了这种情况。
- 容器启动到入口装好拒绝路由之间，`docker exec` 进来的进程可能直连。SSH 在那之后才开放。
- 家目录与宿主机共用（`-v /home/xuqian:/home/xuqian`）：本方案只通过容器网络命名空间隔离网络，**不隔离容器和宿主机**。

### 回滚

用 `rebuild.sh` 替换之后，在宿主机上运行它最后一行「换回旧容器：」后面的命令（同样建议在 tmux 里）：

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN && bash rebuild.sh --rollback my-vscode-sandbox-YYYYMMDDTHHMMSSZ
```

换回也是先验收再交接：停下现在的容器、启动旧容器，旧容器通过 `docker-tun-status` 才接过名字和重启策略，`:checked` 随之改指旧容器的镜像；没通过时现在的容器重新启动，旧容器停着回到原来的名字；旧容器本来就在运行（例如上次换回在验收中被打断后它一直以原名运行）时，它照旧以原名运行、重启策略 `no`，现在的容器回到原来的名字和状态。换下的容器改名停着保留，结束时打印的命令可以再换回去。换回之前，脚本先列出现在的容器自旧容器退下以来在家目录以外改过的文件（账号、密码、软件包这类改动换回之后都不在了），清单存为 `~/docker-tun-backup/换下的容器名.changed`。起点是交接时记下的时刻（`~/docker-tun-backup/旧容器名.retired`，带它的容器 ID、接过名字的容器 ID、这次的清单从哪一刻列起（是否列全并存了下来）和换回结尾对清单的说明；记录在改名之前写下，旧容器改了名才从 `.retiring` 改为 `.retired`，交接在这中间被 `kill -9` 或断电打断时，下次运行按旧容器是否已经改名，把它改为 `.retired` 或删掉）：通常是旧容器退下的那一刻；当时现在的容器本来就停着（手工停下，或上次换回被 `kill -9` 打断后重跑）时，取 Docker 报的它停下的时刻。接过名字的容器若在它自己退下之后又运行过（例如上次换回在验收中被打断，它以原名运行、可能服务过），记录里另外记下它退下的时刻（取它自己的记录，没有记录时取名字里的时间；Docker 只记得最近一次启动，它可能运行过不止一次）：那以后它的改动旧容器也没有，以后每次从它换回旧容器都从那一刻列起（这两个容器之间有几份这样的记录时取最早的），从别的容器换回时不用。现在的容器以前就从被换上的容器接过名字时（它由被换上的容器重建而来，或两者来回换过），或者被换上的容器以前从现在的容器接过名字时（例如重建之后换回、再换回来），从最早那一次交接的时刻列起：那之后现在的容器的改动被换上的容器都没有，中间某次换回可能没能列出（当时容器停着，或那次被打断），现在的容器也可能作为保留容器运行过。几个时刻取最早的。要用这份记录，是因为旧容器退下之后每启动、停下一次，Docker 报的停下时间就变一次（例如上次换回没通过验收或被打断，或者有人启动它看过）。列出时注明起点是哪一个。没有记录时才用 Docker 报的停下时间；这时若旧容器的启动时间晚于它名字里的时间，说明它退下后又运行过，起点不可靠，不列，只说明原因。清单按文件的改动时间（ctime）列出：旧容器退下之后又重建过时，现在容器的镜像里每个文件都是重建时才解包的，都会算进去，所以这时也不列，只说明原因。来回换过时，换下的容器以前让给被换上的容器时列出的改动（例如重建时快照之后旧容器改过的文件），这次换上的容器多半仍然没有；那份清单的起点比这次的早（或者不明，或者这次没有列全）时，结尾另外指出它，那份清单当时可能不全（列的时候 find 报了错）的注明这一点；那次没有列全或没能存下清单、又不在这次清单范围里的，结尾说明这一点，并指出那次运行的日志（没能存下的清单直接打印在里面），那之前它的一些改动被换上的容器多半也没有。让给别的容器时列出的不指出：被换上的容器可能正是后来以它为基底重建的，已经有了（换回成功后，被换上容器的记录改名为 `.returned` 留着，就是为了这个；被打断的换回没来得及改名的，等那个容器再次退下时补改；`--check` 和没有动手就停下的运行不改，所以之后重跑那次的命令，仍然补完并说明是补完）。旧容器的重启策略不是 `no` 时（例如手工改过），验收之前先改为 `no`，接过名字时才设成现在容器的策略，免得验收中途被打断后两个容器随 Docker 一起启动。忘了名字时用 `docker ps -a --filter name=my-vscode-sandbox-` 查看；脚本只接受重建时留下的 `my-vscode-sandbox-时间` 这种名字。`my-vscode-sandbox` 这个名字下没有容器时（例如被删了），旧容器直接改名、设上重启策略 `always` 并启动；这几步不理会中断，哪一步失败时，脚本按 Docker 报告的实际状态打印还差的命令（最后两条是等 `docker-tun-status` 通过、再把 `:checked` 指回它的镜像）；`docker-tun-status` 没有通过时，按它是否还在运行给出命令，启动后又停了下来的，先看 `docker logs`。换回在两次改名之间被打断后重跑同一条命令，走的也是这条路；这时哪一步失败或没有通过，都先说明换下的容器在哪里、怎样换回去（这时可能没有容器在服务）。`my-vscode-sandbox` 没有运行、另有以前重建留下的容器在运行时（多半是上次换回被打断，它占着端口，可能正在服务），换回什么都不改，列出它退下以来在家目录以外改过的文件（存为 `.ran.changed`），给出两条路：先停下它再换回，或者用 `--rollback` 改用它（`failed-` 开头的没通过验收，只给前一条）。换回在交接中途被 `kill -9` 或断电打断后，重跑同一条命令：被换上的容器已经改名为 `my-vscode-sandbox` 的，脚本按记录认出它，补完还差的步骤（设重启策略，被打断前已经设了别的策略就沿用；启动；等 `docker-tun-status` 通过；改指 `:checked`），这几步不理会中断，最后说明换下的容器停在哪里、怎样再换回去，并照记录复述那次换回结尾对清单的说明（列出了多少、清单在哪里，或者为什么没有列；说明里被换上的容器称作 `my-vscode-sandbox`，不用它当时的保留名，复述时也不会指错）。交接在旧容器交出重启策略之后、接替的容器设上之前被打断时，补完和单独换回按 `always` 设置，原来的策略没有记下；原来用的是 `unless-stopped`、`on-failure` 的，事后执行 `docker update --restart=原来的策略 my-vscode-sandbox`，重建被打断后给出的命令也是这样。它停着、而另有以前重建留下的容器在运行时（例如断电后有人启动了换下的容器），什么都不改，给出两条路：先停下那个容器再重跑，或者用 `--rollback` 改用它。哪一步失败时，先说明换下的容器在哪里、怎样换回去（这时可能没有容器在服务），再按 Docker 报告的实际状态给出还差的全部命令；`docker-tun-status` 没有通过时同样先说明这些，再按它是否还在运行给出命令。再跑一次报告早已完成，同样复述那次的说明；换回之后有人停下了它、改了它的重启策略或 `:checked` 时，重跑同一条命令照原样补上，并说明这次做了什么。还没改名的，照常完成换回；在两次改名之间被打断、名字下没有容器的，普通运行或 `--check` 会点名在运行的那个容器并给出两条路（见上面「被 `kill -9` 或断电打断之后」那一条）；之后又断电、没有容器在运行时，点名最近换下的容器，给出用 `--rollback` 换上它的命令，也可以重跑那次的命令。重跑时现在的容器若停着，就列不出它的改动，结尾提示被打断那次列出的清单在 `~/docker-tun-backup`。

2026-12-09 B 批交接时保留了旧容器。需要恢复重建前的环境时，在宿主机运行 `bash ~/vpsinit/WIKI/DOCKER_TUN/rebuild.sh --name my-vscode-sandbox --rollback my-vscode-sandbox-20261209T030813Z`。本次未演练实际换回。新容器沿用了主机名 `2bb3cd8060b9`，也是旧容器 ID 的前缀；宿主机上的 Docker 命令用容器名区分两者。12 月 3 日和 12 月 7 日原地升级的文件备份另存在 `~/docker-tun-backup/`。

按「替换原容器」手工替换之后，在 Docker 宿主机这样换回。把 `old` 设为替换时打印的旧容器名，忘记时用 `docker ps -a --filter name=my-vscode-sandbox-` 查看。新容器不存在时前两步会跳过。

```bash
old=my-vscode-sandbox-YYYYMMDD-HHMMSS
failed=my-vscode-sandbox-failed-$(date +%Y%m%d-%H%M%S)
docker inspect "$old" >/dev/null && {
  if docker inspect my-vscode-sandbox >/dev/null 2>&1; then
    docker update --restart=no my-vscode-sandbox
    docker stop my-vscode-sandbox
    docker rename my-vscode-sandbox "$failed"
  fi
  docker rename "$old" my-vscode-sandbox &&
  docker update --restart=always my-vscode-sandbox &&
  docker start my-vscode-sandbox
}
```

被换下的容器设为 `--restart=no`，否则 Docker 服务重启后它会再次启动并争用 `16798` 端口。2026-11-29 按旧步骤留下的容器名是 `my-vscode-sandbox-before-tun`。

### 清理旧容器和构建产物

验收通过且无需回滚到旧容器时，在 Docker 宿主机执行 `docker rm` 加旧容器名；`rebuild.sh` 留下的 `my-vscode-sandbox-failed-时间` 看完日志后也可以这样删。删掉旧容器之后，它的镜像已经没有标签，可以用 `docker image prune` 清理（只删没有标签、也没有容器在用的镜像）。不要用 `docker container prune` 或 `docker system prune`：它们会删掉所有停着的容器，包括留着用来换回的旧容器。若仍计划以旧容器的写层为基底重建，保留 `ubuntu22-dev-env:pre-tun` 或 `ubuntu22-dev-env-tun:base`。清理旧构建镜像时，先用 `docker image ls --filter dangling=true` 查看清单，再用 `docker image rm` 加确认要删的镜像 ID。`~/docker-tun-backup/` 里的备份、重建日志和清单由你决定何时删除。
