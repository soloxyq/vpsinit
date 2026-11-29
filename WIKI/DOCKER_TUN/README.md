# Docker Ubuntu TUN

这套方案用于 `~/docwork.sh` 启动的 `ubuntu22-dev-env` 开发容器。容器内所有用户的公网 IPv4 TCP 和 UDP 连接都经 `sing-tun0` 转发给 `192.168.5.34:4066` 的无认证 SOCKS5 服务。普通公网 DNS 由 sing-box 接管，经同一代理发送 DoH 查询。`10.0.0.0/8`、`172.16.0.0/12` 和 `192.168.0.0/16` 三段私网，以及 `169.254.0.0/16` 链路本地和 `224.0.0.0/24` 链路本地多播，均使用容器原有路由。本机回环照常工作。

`entrypoint.sh` 在启动 sing-box 前检查接口、TUN 子网、策略规则及表 `2022` 是否冲突。确认可用后先安装或复用拒绝公网直出的路由。TUN 具备配置的地址且接口标志含 `UP`，才安装转发路由；公网和上游选路检查通过后启动 SSH。TUN 消失时拒绝路由继续生效。sing-box 退出会触发容器退出并由 Docker 重启。公网 IPv6 在容器中禁用，公网 ICMP 被拒绝。

`docker-tun-status` 从容器的 sing-box 配置读取接口与上游地址，分别报告 TUN 启用标志、IPv4 地址、公网及直连选路、默认 DNS 的实际路由与应答，以及禁用显式代理的 HTTPS 探测。上游故障时可继续从局域网 SSH 登录执行诊断。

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

宿主机需要 Bash、Python 3、curl、tar、sha256sum、可访问的本地 Docker Engine 和 `/dev/net/tun`。使用公钥时还需 `ssh-keygen`。脚本先验证 SOCKS5 上游能转发 HTTPS，再在临时目录生成专属配置、经代理下载并校验 sing-box，随后构建镜像、创建容器、等待 SSH 并运行 `docker-tun-status`。已有官方归档可传入 `--archive /path/to/sing-box-1.14.4-linux-amd64.tar.gz`。镜像构建仍需能获取 Ubuntu 基础镜像和软件包。

默认容器名为 `my-vscode-sandbox`，SSH 用户为 `dev`，宿主端口为 `16798`，家目录使用卷 `docker-tun-home`。成功后镜像标记为 `ubuntu22-dev-env-tun:installed`，容器重启策略设为 `always`。发现同名容器时脚本在构建前退出。启动或验收失败时会打印日志并清理本次创建的容器，保留家目录卷。仓库中的 `sing-box.json` 可继续作为下一台机器的模板。

### 准备文件和代理

在新机检出包含本目录的仓库。如果改动还在原机的工作区，可以从**原机**传输部署目录。把 `new-host` 换成新机的 SSH 地址；两端需有 rsync。

```bash
target=new-host
ssh "$target" 'mkdir -p ~/vpsinit/WIKI/DOCKER_TUN' &&
rsync -a --exclude='/bin/' --exclude='/.core.*/' \
  ~/vpsinit/WIKI/DOCKER_TUN/ "$target:vpsinit/WIKI/DOCKER_TUN/"
```

接下来在**新机宿主**执行。检查本机 Docker、TUN 设备及 SOCKS5 上游；最后一条命令应输出代理的公网出口 IP。

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN &&
test "$(uname -m)" = x86_64 &&
test -c /dev/net/tun &&
docker info >/dev/null &&
curl --disable --noproxy '' --proxy socks5h://192.168.5.34:4066 \
  -4fsS --max-time 20 https://api.ipify.org
```

`192.168.5.34:4066` 是原部署的局域网代理。换上游时只需修改 `sing-box.json` 中 SOCKS5 出站的 `server` 和 `server_port`，并在手工探测命令中使用新地址。启动器和诊断命令都读取该配置。上游在直连范围外时，会为其单个 IPv4 地址添加直连路由；这项例外对容器内访问该地址的所有端口生效。若与现有网络重叠，在同一 JSON 中调整 TUN 的 `address` 后再启动。

### 构建并启动新容器

手工部署使用与一键安装相同的 [SSH 基础镜像定义](Dockerfile.ssh-base)。它提供用户 `dev`、网络工具和 CA 证书；SSH 主机密钥在容器首次启动时生成。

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

在 Docker 宿主机上执行。宿主须有 `/dev/net/tun`，镜像及已校验的 sing-box 构建目标为 Linux x86_64。基础镜像应含 `bash`、`iproute2`、`python3`、`curl`、`openssh-server` 和 CA 证书。

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN
bash prepare-core.sh
docker build -t ubuntu22-dev-env-tun .
```

`prepare-core.sh` 固定下载并校验 sing-box `1.14.4`。也可传入已下载的官方 `sing-box-1.14.4-linux-amd64.tar.gz`，校验规则相同。生成的核心保存在本地 `bin/`，由构建步骤复制进镜像。

如果要保留旧容器写入 `/etc`、`/usr` 或 `/var` 的内容，先通过 `docker diff my-vscode-sandbox` 核对。可以备份所需文件，也可用以下命令以旧容器写层为基底构建，该命令应在停旧容器前执行。

```bash
docker commit my-vscode-sandbox ubuntu22-dev-env:pre-tun
docker build --build-arg BASE_IMAGE=ubuntu22-dev-env:pre-tun -t ubuntu22-dev-env-tun .
```

家目录由原有的 `/home/xuqian:/home/xuqian` 挂载保留。旧容器未保存到该挂载的 SSH host key 或系统配置，在使用原基础镜像重建时需单独迁移。

### 替换原容器

新镜像构建成功后，停用并保留旧容器，再用原容器名和端口启动。

```bash
docker update --restart=no my-vscode-sandbox &&
docker stop my-vscode-sandbox &&
docker rename my-vscode-sandbox my-vscode-sandbox-before-tun &&
docker run -d \
  --name my-vscode-sandbox \
  --network bridge --dns 8.8.8.8 \
  --device=/dev/net/tun --cap-add=NET_ADMIN \
  --sysctl net.ipv6.conf.all.disable_ipv6=1 \
  --sysctl net.ipv6.conf.default.disable_ipv6=1 \
  --init \
  -p 16798:22 \
  -v /home/xuqian:/home/xuqian \
  --restart always \
  ubuntu22-dev-env-tun
```

`--network bridge` 配合显式公网 DNS，使系统 DNS 请求能经过 TUN。SSH `16798` 从局域网或宿主访问。换到其他私网时，Docker 宿主仍需能访问 SOCKS5 出口。如果局域网或自定义 Docker 网段使用其他地址范围，将实际 CIDR 加入 `entrypoint.sh` 的 `direct_cidrs`。公网来源的 SSH 回复也会按 TUN 规则处理。

## 验收与回滚

### 已创建容器的重启

当前容器已经使用与仓库版本相同的 `ubuntu22-dev-env-tun` 创建，并且保留了 `/dev/net/tun`、`NET_ADMIN`、IPv6 设置和 `always` 重启策略时，只需要在 Docker 宿主机执行：

```bash
docker restart my-vscode-sandbox
```

这会重新运行容器内已安装的入口。启动器复用已有的拒绝路由和匹配的策略规则，只移除已知旧版本的特定规则。遇到冲突时请用 `docker logs` 查看具体条目。

### 从旧版本升级

以现有开发镜像为基础构建一个新标签，保留原镜像。先在宿主机运行以下命令；构建和临时容器测试期间，现有 SSH 服务可以继续使用。测试容器使用独立网络命名空间，不挂载家目录，也不发布 SSH 端口。

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN &&
docker build --build-arg BASE_IMAGE=ubuntu22-dev-env-tun:latest \
  -t ubuntu22-dev-env-tun:checked . &&
bash tests/docker-cycle.sh ubuntu22-dev-env-tun:checked
```

全新检出的目录先运行 `bash prepare-core.sh`。测试通过后，可按「替换原容器」小节保留旧容器，使用新镜像标签 `ubuntu22-dev-env-tun:checked` 和当前实际的端口、数据卷启动。首次部署使用的 `docker-tun-home:/home/dev` 与原开发机的家目录挂载不同。旧容器写层里新增的软件或配置若也要带到新容器，先按前文方法保存快照并以快照为构建基底。

如果已经把新版入口、`config.py`、`policy.py` 和 `docker-tun-status` 安装到现有容器中，直接重启当前容器即可启用。容器写层里的更新随该容器保留，重建时使用包含新版文件的镜像。

### 验证路由与连通性

```bash
docker logs --tail 50 my-vscode-sandbox
docker exec my-vscode-sandbox ip -4 route get 8.8.8.8
docker exec my-vscode-sandbox ip -4 route get 192.168.5.34
docker exec my-vscode-sandbox ip -4 route get 10.0.0.1
docker exec my-vscode-sandbox ip -4 route get 172.18.0.1
docker exec my-vscode-sandbox getent ahostsv4 example.com
docker exec my-vscode-sandbox curl --disable --proxy '' --noproxy '*' -4fsS --max-time 20 https://api.ipify.org
docker exec my-vscode-sandbox docker-tun-status
```

公网路由应显示 `dev sing-tun0`。SOCKS5 出口和私网测试地址应使用原路由，在默认 bridge 上显示 `dev eth0`。路由查询只检查选路。连通性请用实际可达的局域网服务或原 SSH 账号连接宿主机的 `16798`，并测试需要的 UDP 应用。已有的应用代理环境变量可以从使用 TUN 的 shell 中移除，应用便会直接建立由 TUN 接管的连接。

如果私网地址不是文档中的示例，可以传入实际地址：

```bash
docker exec my-vscode-sandbox docker-tun-status --private 10.20.0.1
```

状态检查返回 0 表示所选探测均通过，返回 1 表示检查发现异常，返回 2 表示参数、依赖或配置错误。指定 `--timeout 5` 可设置每项联网检查的时限。`127.0.0.11` 表示 Docker 内置 DNS 代查；私网 DNS 可以按局域网策略直连。诊断会区分这些路径和通过 TUN 的 DNS 应答。

需要验收普通 UDP 时，在含 WSL_TUN 脚本的宿主机仓库里运行以下命令。测试在容器内通过普通 UDP 发送 STUN 请求，验证事务 ID 并报告服务端观察到的出口地址。

```bash
docker exec -i my-vscode-sandbox python3 -I - --timeout 8 \
  < ~/vpsinit/WIKI/WSL_TUN/scripts/xq-proxy/check-udp.py
```

### 2026-11-29 宿主机验收记录

- **隔离容器**。宿主机从开发镜像构建了 `ubuntu22-dev-env-tun:checked`（镜像 ID `e585bb83bd8f`）。`tests/docker-cycle.sh` 确认 SSH 可启动、私网和公网分别按预期选路。测试主动终止 sing-box 后，公网 TCP 连接被拒绝，私网和上游保留原路由；在同一网络命名空间再次启动入口，SSH 和 TUN 恢复。
- **现有开发容器**。`my-vscode-sandbox` 在原容器写层安装了新版入口和诊断工具。宿主机重启该容器后，`docker-tun-status` 的 7 项检查全部通过。`sing-tun0` 已启用，地址为 `172.31.255.1/30`；公网和默认 DNS `8.8.8.8` 走表 `2022`，上游 `192.168.5.34:4066` 和测试私网地址 `192.168.1.1` 走 `eth0`。DNS 收到 A 记录，HTTPS 返回 `200`。

本机以后重建开发容器时，在宿主机执行 `~/docwork.sh`。它的[仓库副本](docwork.sh)使用已验收的 `:checked` 标签、`16798:22` 端口映射和原家目录挂载。脚本用于创建容器；同名容器已存在时按上文的重启或替换步骤操作。

### 回滚

回滚时在 Docker 宿主机运行：

```bash
docker stop my-vscode-sandbox &&
docker rename my-vscode-sandbox my-vscode-sandbox-tun &&
docker rename my-vscode-sandbox-before-tun my-vscode-sandbox &&
docker update --restart=always my-vscode-sandbox &&
docker start my-vscode-sandbox
```

### 清理旧容器和构建产物

验收通过且无需回滚到旧容器时，在 Docker 宿主机执行 `docker rm my-vscode-sandbox-before-tun`。若仍计划以旧容器的写层为基底重建，保留 `ubuntu22-dev-env:pre-tun`。清理旧构建镜像时，先用 `docker image ls --filter dangling=true` 查看清单，再用 `docker image rm` 加确认要删的镜像 ID。
