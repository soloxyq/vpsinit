# Docker Ubuntu TUN

这套方案用于 `~/docwork.sh` 启动的开发容器。容器内所有用户的公网 IPv4 TCP 和 UDP 连接都经 `sing-tun0` 转发给 `192.168.5.34:4066` 的无认证 SOCKS5 服务。普通公网 DNS 由 sing-box 接管，经同一代理发送 DoH 查询。`10.0.0.0/8`、`172.16.0.0/12` 和 `192.168.0.0/16` 三段私网，以及 `169.254.0.0/16` 链路本地和 `224.0.0.0/24` 链路本地多播，均使用容器原有路由。本机回环照常工作。

`entrypoint.sh` 先装好或补齐拒绝公网直出的路由和策略规则，并核对结果。表 `2022` 或规则里有无法识别的条目、装不上时容器退出，SSH 不会启动。随后核对 TUN 名称和子网没有被占用、上游有路由，再启动 sing-box：TUN 具备配置的地址且接口标志含 `UP`，才安装转发路由，并重新核对整套规则和选路。第一次启动 sing-box 之后开放 SSH，不论它是否成功。公网 IPv6 在容器中禁用，公网 ICMP 被拒绝。

sing-box 退出、被杀、起不来，或者配置写坏（JSON 读不出来、TUN 子网被占用等）时，容器和其中的会话继续运行。没有 TUN 时拒绝路由挡住公网，局域网和 SSH 照常，可以登录进去修；入口按 2、4、8 秒直到 30 秒的间隔在原地重启 sing-box，每次启动前先核对并补回规则和拒绝路由。只有这一步做不到（例如出现无法识别的策略规则）时容器才退出，由 Docker 重启。sshd 也一样：它退出，或者 `sshd -t` 不接受配置时，容器照常运行，入口约每 10 秒重试一次，配置修好后 SSH 自动开放；反复出现的同一个错误只记一次日志。sing-box 以 root 运行，只保留 `NET_ADMIN`、`NET_RAW` 两项能力，并设置 `no_new_privs`。

`docker-tun-status` 从容器的 sing-box 配置读取接口与上游地址，逐项报告 TUN 标志与地址、整套策略规则和拒绝路由、IPv6、核心加载的配置和二进制是否就是磁盘上的、部署文件和配置目录是否只有 root 能改写（符号链接一律算异常）、22 端口是否由 root 监听（读内核的套接字表，不连接）、公网与直连选路、SOCKS5 握手、默认 DNS 的实际路由与应答，以及禁用显式代理的 HTTPS 探测。上游故障时可继续从局域网 SSH 登录执行诊断。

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

宿主机需要 Bash、Python 3、curl、tar、sha256sum、可访问的本地 Docker Engine 和 `/dev/net/tun`。使用公钥时还需 `ssh-keygen`。脚本先在临时目录生成并校验专属配置，再验证 SOCKS5 上游能转发 HTTPS，经代理下载并校验 sing-box，随后构建镜像、创建容器、等待 TUN 和 SSH 就绪并运行 `docker-tun-status`。已有官方归档可传入 `--archive /path/to/sing-box-1.14.4-linux-amd64.tar.gz`。镜像构建仍需能获取 Ubuntu 基础镜像和软件包。

默认容器名为 `my-vscode-sandbox`，SSH 用户为 `dev`，宿主端口为 `16798`，家目录使用卷 `docker-tun-home`。成功后镜像标记为 `ubuntu22-dev-env-tun:installed`，容器重启策略设为 `always`。发现同名容器时脚本在构建前退出。启动或验收失败时会打印日志并清理本次创建的容器，保留家目录卷。仓库中的 `sing-box.json` 可继续作为下一台机器的模板；本机输入的上游只写进镜像，以后升级请用下文的方法，它们会保留容器自己的配置。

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

`192.168.5.34:4066` 是原部署的局域网代理。换上游时只需修改 `sing-box.json` 中 SOCKS5 出站的 `server` 和 `server_port`，并在手工探测命令中使用新地址。启动器和诊断命令都读取该配置。上游在直连范围外时，会为其单个 IPv4 地址添加查主路由表的策略规则；这项例外对容器内访问该地址的所有端口生效。若与现有网络重叠，在同一 JSON 中调整 TUN 的 `address` 后再启动。`config.py` 在构建、启动和诊断时都会拒绝开启 `auto_route`、DNS 不经 SOCKS5 出站或缺少 53 端口接管的配置；核心也只能有这一个 SOCKS5 出站，不能有 `endpoints`，不能绑定网卡（`bind_interface`、`default_interface`、`auto_detect_interface`），DNS 服务器不能为空，ICMP 拒绝规则必须保留。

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

在 Docker 宿主机上执行。宿主须有 `/dev/net/tun`，镜像及已校验的 sing-box 构建目标为 Linux x86_64。基础镜像应含 `bash`、`iproute2`、`python3`、`curl`、`setpriv`（`util-linux`）、`openssh-server` 和 CA 证书。

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN &&
bash prepare-core.sh &&
docker build -t ubuntu22-dev-env-tun:candidate . &&
bash tests/docker-cycle.sh ubuntu22-dev-env-tun:candidate &&
docker tag ubuntu22-dev-env-tun:candidate ubuntu22-dev-env-tun:checked
```

`prepare-core.sh` 固定下载并校验 sing-box `1.14.4`。也可传入已下载的官方 `sing-box-1.14.4-linux-amd64.tar.gz`，校验规则相同。生成的核心保存在本地 `bin/`，由构建步骤复制进镜像。隔离测试通过之后才打 `:checked` 标签，`docwork.sh` 用的就是这个标签。

如果要保留旧容器写入 `/etc`、`/usr` 或 `/var` 的内容，先通过 `docker diff my-vscode-sandbox` 核对。可以备份所需文件，也可以先执行 `docker commit my-vscode-sandbox ubuntu22-dev-env:pre-tun`，再给上面的 `docker build` 加上 `--build-arg BASE_IMAGE=ubuntu22-dev-env:pre-tun`，以旧容器写层为基底。

家目录由原有的 `/home/xuqian:/home/xuqian` 挂载保留。旧容器未保存到该挂载的 SSH host key 或系统配置，在使用原基础镜像重建时需单独迁移。

### 替换原容器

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

`--network bridge` 配合显式公网 DNS，使系统 DNS 请求能经过 TUN。SSH `16798` 从局域网或宿主访问。换到其他私网时，Docker 宿主仍需能访问 SOCKS5 出口。如果局域网或自定义 Docker 网段使用其他地址范围，将实际 CIDR 加入 `policy.py` 的 `DIRECT_CIDRS`（最多 10 段），入口和诊断都读取这一份；改过 `DIRECT_CIDRS` 后要重新「重建镜像」并「替换原容器」，`upgrade.sh` 只做原地更新、不负责变更直连段。从公网直接 SSH 连不进来（原因见[已知限制](#已知限制)），要先登录宿主，或走地址在直连网段内的 VPN。

## 验收与回滚

### 已创建容器的重启

容器保留了 `/dev/net/tun`、`NET_ADMIN`、IPv6 设置和 `always` 重启策略时，只需要在 Docker 宿主机执行：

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

不必重启容器。在容器里以 root 改好 `/etc/sing-box/docker-tun.json`，先检查，再让入口用它重新启动核心：

```bash
docker exec my-vscode-sandbox sh -ec '
  python3 -I /usr/local/lib/docker-tun/config.py /etc/sing-box/docker-tun.json
  sing-box check -c /etc/sing-box/docker-tun.json
  kill "$(pidof sing-box)"'
```

SSH 会话不断，公网连接要重新建立。通常几秒后恢复（入口等 2 秒再启动核心），核心刚失败过时下一次启动最多再等 30 秒；之后运行 `docker-tun-status` 确认。只适用于 2026-11-30 以后的入口，更早的入口在核心退出时结束容器。

改动只在容器写层生效：以后如果用旧镜像（`docwork.sh` 或 `docker run`）重建容器，会回到旧上游；而且因为 `HEALTHCHECK` 只做 `--local` 检查、不联网探测上游，`docker ps` 仍会显示 `healthy`。确认新上游可用后，再按下方「重建镜像」固化到镜像。

### 更新 sing-box 核心

`prepare-core.sh` 固定下载并校验 `1.14.4`。换版本要改它的三处：第 5 行的归档名、第 6 行的官方 SHA-256、第 18 行下载地址里的 `v1.14.4`。然后运行 `bash prepare-core.sh`，它校验归档、用新核心对仓库模板执行 `sing-box check`，结果放在 `bin/sing-box`；宿主机下载不了时可以在容器里运行，`bin/` 在共享的家目录里。

接着按下方「重建镜像」或「压平重建」构建，但要把其中的 `docker cp my-vscode-sandbox:/usr/local/bin/sing-box "$stage/bin/sing-box"` 换成 `cp bin/sing-box "$stage/bin/sing-box"`，否则复制进镜像的仍是容器里的旧核心。构建时会用新核心对本机配置执行 `sing-box check`，`docker-cycle.sh` 也用它跑一遍。最后按「替换原容器」切换，用 `docker exec my-vscode-sandbox sing-box version` 确认版本。不要直接替换运行中容器里的二进制。

### 修改容器内的 sshd 配置

先写 drop-in 或改配置文件，用 `sshd -t` 校验通过再发 `SIGHUP` 热重载，新开一个终端确认登录正常后再关闭旧会话：

```bash
docker exec my-vscode-sandbox sh -ec '
  /usr/sbin/sshd -t
  kill -HUP "$(cat /run/sshd.pid)"'
```

按 [Dockerfile.ssh-base](Dockerfile.ssh-base) 首次部署会关闭密码登录；从已有开发镜像迁移则保留原镜像的 `sshd` 登录策略（例如本机为方便同事临时使用而同时保留密码与公钥登录）。

配置改错了也不必慌：sshd 退出后容器照常运行，核心和容器里的其他进程都不受影响，`docker logs` 里有 `sshd rejects its configuration` 和 `sshd -t` 的报错，`docker-tun-status` 的「SSH 服务」一项失败。在宿主机用 `docker exec` 改好文件（例如 `docker exec -it my-vscode-sandbox vi /etc/ssh/sshd_config.d/出错的文件.conf`）。入口约 10 秒内重新启动 sshd（sing-box 也在反复重启时可能再晚十来秒），sshd 稳定运行 10 秒后日志里出现 `SSH is open again`；以 `docker-tun-status` 的「SSH 服务」一项为准。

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

`--check` 比较文件、确认现有容器通过 `docker-tun-status`、用新的 `config.py` 读一遍容器里的配置、核对两边的直连网段相同，再以容器的镜像启动一个临时隔离容器、换上新文件运行 `tests/docker-cycle.sh`；它不停止、不改动现有容器。正式运行重复这些检查，把原来的文件备份到 `~/docker-tun-backup/`，然后停止容器、替换、启动并运行 `docker-tun-status`。容器里的会话会在这时断开。替换中途失败、被中断（包括终端断开）或验收不通过时自动放回原来的文件并重新启动，放回期间不理会 Ctrl-C。返回 0 才表示容器里已经是要装的文件并通过了验收。之后想退回，用它最后打印的 `--rollback` 命令。

- 宿主机要有 GNU tar、util-linux 的 `flock` 和 `setsid`、Python 3.6 以上；缺少时在停止容器之前就会退出。
- `upgrade.sh` 不变更直连段。要调整直连网段，先改好本目录 `policy.py` 的 `DIRECT_CIDRS`，再按「重建镜像」和「替换原容器」重做；若用 `upgrade.sh` 升级且两边直连段不一致，脚本会拒绝并提示重建。
- 升级被强行终止时（`kill -9`、断电），文件可能只换了一半，容器可能停着；断电或 Docker 服务重启之后，`--restart always` 会让它带着这些文件启动，可能反复重启。再运行一次 `bash upgrade.sh`，它会指出该放回哪个备份。
- 从停着的或者本来就没通过验收的容器放回时，没有可以退回的状态：装好备份里的文件，验收没通过也留着，并返回非零。这时换下的文件另存为带 `-unverified` 后缀的目录，只作留底。
- 文件以 root 属主写入：打包时显式设为 0，不依赖 `docker cp` 对宿主文件属主的处理。部署文件若能被普通用户改写，`docker-tun-status` 会报告 `[FAIL] 部署文件`。

原地升级只改容器写层。以后用 `docwork.sh` 或 `docker run` 从旧镜像重建时会回到旧文件，所以之后还应重建一次镜像。`HEALTHCHECK` 也要等重建后的容器才有。

### 重建镜像

以现有容器的快照为基底，保留写层里的软件、SSH 主机密钥，以及容器自己的 sing-box 核心和配置。不要直接在本目录执行 `docker build`，那会把镜像里的上游改回仓库模板的地址。

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN &&
stage=$(mktemp -d) &&
mkdir "$stage/bin" &&
cp Dockerfile .dockerignore entrypoint.sh status.py config.py policy.py "$stage/" &&
docker cp my-vscode-sandbox:/usr/local/bin/sing-box "$stage/bin/sing-box" &&
docker cp my-vscode-sandbox:/etc/sing-box/docker-tun.json "$stage/sing-box.json" &&
docker commit my-vscode-sandbox ubuntu22-dev-env-tun:base &&
docker build --build-arg BASE_IMAGE=ubuntu22-dev-env-tun:base \
  -t ubuntu22-dev-env-tun:candidate "$stage" &&
bash tests/docker-cycle.sh ubuntu22-dev-env-tun:candidate &&
docker tag ubuntu22-dev-env-tun:candidate ubuntu22-dev-env-tun:checked
```

`docker commit` 期间容器会暂停几秒。测试通过后可按「替换原容器」换用新镜像，也可以留到下次需要重建时再用。

#### 压平重建（清理叠加层与 `/tmp` 体积）

如果容器写层反复叠加、`/tmp` 或 apt 缓存占用了大量空间，先通过 `export`/`import` 压成单层基础镜像，再按 `Dockerfile` 重新安装 TUN 文件和 `HEALTHCHECK`（`docker import` 会丢掉原镜像的元数据，因此必须显式保留 `ENV`；若原容器设置了非默认的 `User` 或 `WorkingDir`，也应一并加 `--change "USER ..."` / `--change "WORKDIR ..."`）：

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN &&
docker inspect -f 'User={{.Config.User}} WorkingDir={{.Config.WorkingDir}} Env={{json .Config.Env}}' my-vscode-sandbox &&
docker commit my-vscode-sandbox ubuntu22-dev-env-tun:snapshot &&
{ docker rm -f tun-flat 2>/dev/null || true; } &&
docker run --name tun-flat --network none --no-healthcheck --entrypoint /bin/sh \
  ubuntu22-dev-env-tun:snapshot -ec 'find /tmp -mindepth 1 -delete; apt-get clean; du -sh /tmp' &&
(
  set -euo pipefail
  args=()
  while IFS= read -r line; do
    [[ -z $line ]] && continue
    key="${line%%=*}"
    val="${line#*=}"
    val="${val//\\/\\\\}"
    val="${val//\"/\\\"}"
    args+=(--change "ENV ${key}=\"${val}\"")
  done < <(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' my-vscode-sandbox)
  docker export tun-flat | docker import "${args[@]}" - ubuntu22-dev-env-tun:flat
  docker rm tun-flat
) &&
stage=$(mktemp -d) &&
mkdir "$stage/bin" &&
cp Dockerfile .dockerignore entrypoint.sh status.py config.py policy.py "$stage/" &&
docker cp my-vscode-sandbox:/usr/local/bin/sing-box "$stage/bin/sing-box" &&
docker cp my-vscode-sandbox:/etc/sing-box/docker-tun.json "$stage/sing-box.json" &&
docker build --build-arg BASE_IMAGE=ubuntu22-dev-env-tun:flat \
  -t ubuntu22-dev-env-tun:candidate "$stage" &&
rm -rf -- "$stage" &&
docker run --rm --network none --no-healthcheck --entrypoint /bin/sh ubuntu22-dev-env-tun:candidate \
  -ec 'test "$(stat -c %a /tmp)" = 1777; ls /etc/ssh/ssh_host_*_key; getcap /usr/bin/ping | grep cap_net_raw; env' &&
bash tests/docker-cycle.sh ubuntu22-dev-env-tun:candidate &&
docker tag ubuntu22-dev-env-tun:candidate ubuntu22-dev-env-tun:checked &&
docker image rm ubuntu22-dev-env-tun:snapshot ubuntu22-dev-env-tun:flat
```

`/tmp` 不是 `1777`、缺少 SSH 主机密钥或 `ping` 丢了 `cap_net_raw` 时，命令在打 `:checked` 之前停下。核对输出的环境变量后，再按「替换原容器」切换。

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
- `[WARN]` 值得知道但不算失败：默认 DNS 是局域网地址（域名不经代理）、由 Docker 内置 DNS `127.0.0.11` 或本地解析器代查（上游路径未知），或者入口版本较旧、没有记录核心加载的配置。
- 返回 0 表示没有异常，1 表示检查发现异常，2 表示参数、依赖或配置错误。

`--private 10.20.0.1` 换一个私网测试地址，`--timeout 8` 设置每项联网检查的时限。`--udp` 另发一个普通 UDP 的 STUN 请求，核对事务 ID 并报告服务端看到的出口地址；上游不支持 UDP ASSOCIATE 时只有这一项会失败，因为 DNS 走 TCP 上的 DoH。`--local` 只检查本机状态，不发任何网络请求。

用新版 `Dockerfile` 构建的镜像带 `HEALTHCHECK`，每 60 秒以 `--local` 检查一次。规则或拒绝路由被改动、TUN 消失、出现 IPv6 地址、配置或核心二进制改过而没有重启、部署文件能被普通用户改写或成了符号链接、22 端口没有 root 在监听，`docker ps` 都会显示 `unhealthy`。Docker 本身不会因此重启容器；装了 autoheal 之类的工具时它们会重启，请把这个容器排除在外。

### 测试

```bash
cd ~/vpsinit/WIKI/DOCKER_TUN
for t in policy status entrypoint install upgrade; do python3 -B tests/test_$t.py; done
bash tests/docker-cycle.sh ubuntu22-dev-env-tun:candidate
```

前五个文件离线运行，不需要 root、Docker 或网络，但要 Python 3.9 或更新（宿主机较旧时在容器里运行）。`test_policy.py` 断言规则的顺序和内容，包括在任意一步中断、换了上游之后重跑必然补全；`test_entrypoint.py` 用替身程序运行真实的入口脚本；`test_install.py`、`test_upgrade.py` 用替身 `docker` 演练两个宿主脚本，后者还让每一次 `docker` 调用依次失败或被中断，核对容器最后的文件与脚本自己的报告一致。`docker-cycle.sh` 必须在 Docker 宿主机上运行：它在一次性容器的独立命名空间里杀掉 sing-box，核对公网对 root 和普通用户、TCP 和 UDP 都被拒绝，并用删掉规则或拒绝路由的对照确认这些断言会失败，再检查原地恢复，核心起不来、配置写坏时 SSH 仍在且修好就恢复，sshd 配置写坏后重载时核心和入口不受影响、修好后 SSH 自动恢复，以及同一命名空间内的再次启动。第二个参数可以是一个目录，其中的文件会替换镜像里对应的文件。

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
| 「换上游」命令、宿主机上的 `--fingerprint` 比对、`upgrade.sh` 的自动放回和 `--rollback`、新版 `install.sh`、`HEALTHCHECK` 报 `unhealthy`、回滚命令 | **没有在宿主机上运行过** | — |
| 两处边界修正（2026-12-06 全量审查后）：`status.py` 的 SOCKS5 握手应答分段到达时循环读满 2 字节（原来单次 `recv(2)` 可能误报失败）；`entrypoint.sh` 先写 `/run/docker-tun.loaded.new` 再改名，`HEALTHCHECK` 并发读取不会读到截断的空记录 | 离线测试全部通过：策略 20、诊断 20（新增分段应答 1 项）、入口 24、安装 13、升级 40；`bash -n` 通过。**尚未用 `upgrade.sh` 部署到现有容器**，容器内 `--fingerprint` 的 `status.py`、`entrypoint.sh` 会与仓库不同，直到下次升级 | 2026-12-06，仓库 |

以后再改入口时，在宿主机通过 `bash upgrade.sh --check` 之前，不要替换正在使用的容器。

本机以后重建开发容器时，在宿主机执行 `~/docwork.sh`。它的[仓库副本](docwork.sh)使用已验收的 `:checked` 标签、`16798:22` 端口映射和原家目录挂载。脚本用于创建容器；同名容器已存在时按上文的重启、升级或替换步骤操作。

### 已知限制

- 只接管 IPv4。`169.254.0.0/16` 等直连段和局域网 DNS 不经代理。
- 公网客户端连不进容器发布的端口。`eth0` 的 `rp_filter` 为 1（严格）：公网源地址的反向选路是 `sing-tun0`，核心停止时是 `unreachable`，都不是 `eth0`，入站包被内核丢弃。`ip route get 容器地址 from 8.8.8.8 iif eth0` 返回 `Invalid cross-device link`，换成局域网源地址则正常（2026-11-30，核心运行时）。放宽 `rp_filter` 后回复仍会进 TUN，到不了客户端。没有用真实公网客户端测过。
- 上一条不能当防火墙用：方案不设置、也不检查 `rp_filter`；宿主上的 `docker-proxy`、SNAT 或端口转发工具会把来源换成网桥或局域网地址，这样的连接进得来。
- 强绑 `eth0` 的选路不走默认网关，普通用户可把包指定到 `eth0`，但发不出去。2026-11-30 核对 `ip -4 route get 8.8.8.8 oif eth0` 返回 `dev eth0 src 172.17.0.2`、不带 `gateway`（`192.168.5.34 oif eth0` 则带 `via 172.17.0.1`），`SO_BINDTODEVICE("eth0")` 在普通用户下因缺少 `CAP_NET_RAW` 返回 `EPERM`。2026-12-03 在容器内以普通用户用 `IP_PKTINFO`、`IP_UNICAST_IF`、`ping -I eth0` 三种方式强绑 `eth0` 发公网包：内核均在网桥上为公网地址发送 ARP，默认网桥无人应答（容器内 `eth0` 的 `proxy_arp` 为 0，宿主网桥的设置没有直接读取），邻居项变为 `FAILED`，包没有发出。所以这一点依赖网络：换成 macvlan 网络时取决于局域网有没有设备代答 ARP，换成 ipvlan 的 L3 模式（不做 ARP）则会直接泄漏；改网络模式之前，要先给容器加一层不依赖路由的出站过滤（见 [TUN 方案对比](../TUN方案对比.md) 的 Docker 待办）。
- 防直连只有路由一层。容器里有 root 权限的程序可以删掉它，`docker-tun-status` 和 `HEALTHCHECK` 能发现，但只在 sing-box 下次启动前自动补回。
- 容器启动到入口装好拒绝路由之间，`docker exec` 进来的进程可能直连。SSH 在那之后才开放。
- 家目录与宿主机共用（`-v /home/xuqian:/home/xuqian`）：本方案只通过容器网络命名空间隔离网络，**不隔离容器和宿主机**。

### 回滚

本机现状：2026-11-30 完成镜像重建与容器替换后，旧容器、旧镜像及 `~/docker-tun-backup/` 中的备份均已清理，`ubuntu22-dev-env-tun:checked` 是宿主机上的唯一镜像，因此本机当前没有可回退的旧容器或旧镜像；以下回滚步骤留作日后再次替换容器时使用。

在 Docker 宿主机运行。把 `old` 设为替换时打印的旧容器名，忘记时用 `docker ps -a --filter name=my-vscode-sandbox-` 查看。新容器不存在时前两步会跳过。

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

验收通过且无需回滚到旧容器时，在 Docker 宿主机执行 `docker rm` 加旧容器名。若仍计划以旧容器的写层为基底重建，保留 `ubuntu22-dev-env:pre-tun` 或 `ubuntu22-dev-env-tun:base`。清理旧构建镜像时，先用 `docker image ls --filter dangling=true` 查看清单，再用 `docker image rm` 加确认要删的镜像 ID。`~/docker-tun-backup/` 里的备份由你决定何时删除。
