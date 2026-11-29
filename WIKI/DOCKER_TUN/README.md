# Docker Ubuntu TUN

这套方案用于 `~/docwork.sh` 启动的 `ubuntu22-dev-env` 开发容器。容器内所有用户的公网 IPv4 TCP 和 UDP 连接都经 `sing-tun0` 转发给 `192.168.5.34:4066` 的无认证 SOCKS5 服务。普通公网 DNS 由 sing-box 接管，经同一代理发送 DoH 查询。`10.0.0.0/8`、`172.16.0.0/12` 和 `192.168.0.0/16` 三段私网，以及 `169.254.0.0/16` 链路本地和 `224.0.0.0/24` 链路本地多播，均使用容器原有路由。本机回环照常工作。

`entrypoint.sh` 先安装一条拒绝公网直出的 IPv4 策略路由，再启动 sing-box。TUN 就绪后才启动 SSH。TUN 接口消失时拒绝路由继续生效，sing-box 退出后容器随之退出，由 Docker 重启。公网 IPv6 在容器中禁用，公网 ICMP 被拒绝。

## 在其他机器上首次部署

以下命令适用于已安装 Docker Engine 的 Linux x86_64 宿主机。新机可以从官方 Ubuntu 22.04 镜像开始，首次启动时创建容器和家目录数据卷。原开发机已有同名容器时，请看下方「迁移已有开发容器」。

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

`192.168.5.34:4066` 是原部署的局域网代理。异地部署时先确定实际可达的无认证 SOCKS5 地址。如需替换，更新上方测试命令、`sing-box.json` 中的 `server` 和 `server_port`，以及 `entrypoint.sh` 里对上游执行的 `ip -4 route get`。上游地址应走原路由，位于默认直连范围外时，把它的 IPv4 `/32` 加入 `direct_cidrs`。以下验收命令中的上游地址也随之替换。

### 构建并启动新容器

以下基础镜像提供 SSH 用户 `dev`、网络工具和 CA 证书。SSH 主机密钥在容器首次启动时生成。

```bash
docker build -t docker-tun-ssh-base:22.04 - <<'DOCKERFILE'
FROM ubuntu:22.04
RUN apt-get update \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      bash ca-certificates curl iproute2 openssh-server \
 && rm -rf /var/lib/apt/lists/* \
 && rm -f /etc/ssh/ssh_host_*_key /etc/ssh/ssh_host_*_key.pub \
 && useradd --create-home --shell /bin/bash dev \
 && printf '%s\n' 'PasswordAuthentication no' 'KbdInteractiveAuthentication no' \
      'PermitRootLogin no' > /etc/ssh/sshd_config.d/10-docker-tun.conf
DOCKERFILE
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

在 Docker 宿主机上执行。宿主须有 `/dev/net/tun`，镜像及已校验的 sing-box 构建目标为 Linux x86_64。基础镜像应含 `bash`、`ip`、`openssh-server` 和 CA 证书。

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

`--network bridge` 配合显式公网 DNS，使系统 DNS 请求能经过 TUN。SSH `16798` 从局域网或宿主访问。换到其他私网时，Docker 宿主仍需能访问 SOCKS5 出口。如果局域网或自定义 Docker 网段使用其他地址范围，将实际 CIDR 加入 `entrypoint.sh` 的 `direct_cidrs`。如果更换 SOCKS5 出口，同步修改 `sing-box.json` 和入口脚本的就绪检查。公网来源的 SSH 回复也会按 TUN 规则处理。

## 验收与回滚

### 已创建容器的重启

当前容器已经使用与仓库版本相同的 `ubuntu22-dev-env-tun` 创建，并且保留了 `/dev/net/tun`、`NET_ADMIN`、IPv6 设置和 `always` 重启策略时，只需要在 Docker 宿主机执行：

```bash
docker restart my-vscode-sandbox
```

这会重新运行入口脚本。入口脚本会先清理自己上一次留下的固定策略路由，再启动 sing-box、等待 `sing-tun0`，然后启动 SSH。无需再次执行 `docker run`。

如果当前镜像是在仓库改为通用私网规则之前构建的，在 Docker 宿主机停止容器、更新入口后再启动。`docker restart` 会复用容器里现有的入口脚本。

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN &&
bash -n entrypoint.sh && chmod 0755 entrypoint.sh &&
docker stop my-vscode-sandbox &&
docker cp entrypoint.sh my-vscode-sandbox:/usr/local/sbin/docker-tun-entrypoint &&
docker start my-vscode-sandbox
```

这一步只更新当前容器的写层。以后重新构建 `ubuntu22-dev-env-tun` 时，Dockerfile 会把同一版本固化到镜像。

### 验证路由与连通性

```bash
docker logs --tail 50 my-vscode-sandbox
docker exec my-vscode-sandbox ip -4 route get 8.8.8.8
docker exec my-vscode-sandbox ip -4 route get 192.168.5.34
docker exec my-vscode-sandbox ip -4 route get 10.0.0.1
docker exec my-vscode-sandbox ip -4 route get 172.18.0.1
docker exec my-vscode-sandbox getent ahostsv4 example.com
docker exec my-vscode-sandbox curl --disable --proxy '' --noproxy '*' -4fsS --max-time 20 https://api.ipify.org
```

公网路由应显示 `dev sing-tun0`。SOCKS5 出口和私网测试地址应使用原路由，在默认 bridge 上显示 `dev eth0`。路由查询只检查选路。连通性请用实际可达的局域网服务或原 SSH 账号连接宿主机的 `16798`，并测试需要的 UDP 应用。已有的应用代理环境变量可以从使用 TUN 的 shell 中移除，应用便会直接建立由 TUN 接管的连接。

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
