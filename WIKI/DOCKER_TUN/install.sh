#!/bin/bash
set -euo pipefail

usage() {
    cat <<'EOF'
用法：bash install.sh [--check] [--pubkey 客户端公钥.pub] [--ssh-port 16798] [--archive 官方归档]
在 Linux x86_64 Docker 宿主机首次部署。运行时输入无认证 SOCKS5 节点 IPv4 和端口。
--check 只做构建之前的检查（配置、TUN 设备、ip_tables、Docker、同名容器、上游 HTTPS），不改动宿主机。
默认创建 my-vscode-sandbox，使用 docker-tun-home 保存 /home/dev。
EOF
}

die() { printf 'docker-tun: %s\n' "$*" >&2; exit 1; }

src=$(cd -- "$(dirname -- "$0")" && pwd)
name=my-vscode-sandbox
image=ubuntu22-dev-env-tun:installed
pubkey=
ssh_port=16798
archive=
check_only=
while (( $# )); do
    case $1 in
        --help|-h) usage; exit 0 ;;
        --check) check_only=1; shift ;;
        --pubkey|--ssh-port|--archive)
            [[ -n ${2:-} ]] || die "$1 缺少参数"
            case $1 in
                --pubkey) pubkey=$2 ;;
                --ssh-port) ssh_port=$2 ;;
                --archive) archive=$2 ;;
            esac
            shift 2 ;;
        *) usage >&2; die "未知参数 $1" ;;
    esac
done
[[ $ssh_port =~ ^[0-9]{1,5}$ ]] && (( 10#$ssh_port >= 1 && 10#$ssh_port <= 65535 )) ||
    die 'SSH 宿主端口须在 1 到 65535 之间'
ssh_port=$((10#$ssh_port))

printf 'SOCKS5 节点 IPv4：' >&2
IFS= read -r proxy_ip || die '需要输入 SOCKS5 IPv4 地址'
printf 'SOCKS5 端口（1–65535）：' >&2
IFS= read -r proxy_port || die '需要输入 SOCKS5 端口'

stage=$(mktemp -d)
created=
cleanup() {
    local rc=${1:-$?}
    trap '' HUP INT QUIT PIPE TERM
    trap - EXIT
    set +e
    if [[ -n $created ]]; then
        # A docker client may handle a signal although it was started with it ignored. In a session of its own it
        # gets none from the terminal.
        if setsid -w true 2>/dev/null; then docker() { setsid -w docker "$@"; }; fi
        docker logs --tail 20 "$created" >&2
        docker rm -f "$created" >&2 || printf 'docker-tun: 容器没有删掉，请执行：docker rm -f %s\n' "$created" >&2
    fi
    rm -rf -- "$stage"
    exit "$rc"
}
trap cleanup EXIT
# Not "exit": a second signal, before cleanup has come to ignoring them, would then end the trap above at once.
trap 'cleanup 129' HUP
trap 'cleanup 130' INT
trap 'cleanup 131' QUIT
trap 'cleanup 141' PIPE
trap 'cleanup 143' TERM

python3 -I "$src/config.py" "$src/sing-box.json" --set-proxy "$proxy_ip" "$proxy_port" > "$stage/sing-box.json"
[[ $(uname -sm) == 'Linux x86_64' ]] || die '当前安装包适用于 Linux x86_64'
test -c /dev/net/tun || die '宿主机缺少 /dev/net/tun 字符设备'
# The egress filter (iptables-legacy in the container) needs ip_tables in the host's kernel, which a container
# cannot load. Docker loads it where it uses iptables-legacy.
test -e /proc/net/ip_tables_names ||
    die '宿主内核没有加载 ip_tables：先执行 sudo modprobe ip_tables，并写进 /etc/modules-load.d/ 让开机自动加载'
security=$(docker info --format '{{range .SecurityOptions}}{{println .}}{{end}}') ||
    die '请先安装并启动 Docker，确认当前用户可访问 Docker daemon'
if [[ $security == *name=rootless* || $security == *name=userns* ]]; then
    printf '%s\n' 'Docker 使用用户命名空间；宿主 UID/GID 与容器可能不同，设备权限需在容器启动后验证。' >&2
else
    # Rootful Docker recreates the node with the host UID, GID and mode.
    node=$(stat -Lc '%u %g %a' /dev/net/tun)
    read -r owner group mode <<< "$node"
    if [[ $owner == 990 ]]; then
        required=0600
    elif [[ $group == 990 ]]; then
        required=0060
    else
        required=0006
    fi
    (( (8#$mode & required) == required )) ||
        die "宿主 /dev/net/tun（$owner:$group，模式 $mode）的权限位不允许 UID 990、GID 990 读写"
fi
existing=$(docker container ls -aq --filter "name=^/$name$")
[[ -z $existing ]] || die "容器 $name 已存在；首次部署已退出"
if [[ -z $pubkey && -z $check_only && -t 0 ]]; then
    printf 'SSH 客户端公钥文件路径（直接回车可通过 docker exec 登录）：' >&2
    IFS= read -r pubkey || die '公钥输入已中止'
fi
if [[ -n $pubkey ]]; then
    [[ $pubkey != '~/'* ]] || pubkey="$HOME/${pubkey:2}"
    [[ -f $pubkey && -r $pubkey ]] || die "无法读取公钥文件 $pubkey"
    mapfile -t keys < "$pubkey"
    [[ ${#keys[@]} == 1 && ${keys[0]:-} =~ ^(ssh-|ecdsa-|sk-)[^[:space:]]+[[:space:]] ]] ||
        die '请提供单行 OpenSSH 公钥文件（.pub）'
    printf '%s\n' "${keys[0]}" | ssh-keygen -lf - >/dev/null || die 'OpenSSH 公钥无效'
fi
if [[ -n $archive ]]; then
    [[ -f $archive && -r $archive ]] || die "无法读取归档 $archive"
fi

proxy_url="socks5h://$proxy_ip:$proxy_port"
printf '正在验证通过 %s 访问 HTTPS…\n' "$proxy_url"
curl --disable --noproxy '' --proxy "$proxy_url" -4fsS --connect-timeout 5 \
    --max-time 20 --output /dev/null https://api.ipify.org || die 'SOCKS5 上游 HTTPS 探测失败'
if [[ -n $check_only ]]; then
    printf '检查通过，没有改动宿主机。\n'
    exit 0
fi

cp -- "$src"/{Dockerfile,.dockerignore,prepare-core.sh,entrypoint.sh,config.py,policy.py,status.py} "$stage/"
if [[ -n $archive ]]; then
    bash "$stage/prepare-core.sh" "$archive"
else
    https_proxy="$proxy_url" bash "$stage/prepare-core.sh"
fi
docker build -t docker-tun-ssh-base:22.04 - < "$src/Dockerfile.ssh-base"
docker build --build-arg BASE_IMAGE=docker-tun-ssh-base:22.04 --iidfile "$stage/image.id" "$stage"
built_image=$(<"$stage/image.id")

# Use the immutable container ID for cleanup, even if a concurrent install wins the name.
created=$(docker create --name "$name" --network bridge --dns 8.8.8.8 \
    --device=/dev/net/tun --cap-add=NET_ADMIN \
    --sysctl net.ipv6.conf.all.disable_ipv6=1 --sysctl net.ipv6.conf.default.disable_ipv6=1 \
    --init -p "$ssh_port:22" -v docker-tun-home:/home/dev "$built_image")
docker start "$created" >/dev/null
for ((attempt=0; attempt<30; attempt++)); do
    [[ $(docker inspect -f '{{.State.Running}}' "$created") == true ]] || die '容器启动失败'
    # SSH also answers while a core cannot start, so ask for the local state first.
    if docker exec "$created" docker-tun-status --local >/dev/null 2>&1 &&
        docker exec "$created" ssh-keyscan -T 1 -t ed25519 127.0.0.1 >/dev/null 2>&1; then
        break
    fi
    sleep 1
done
if (( attempt == 30 )); then
    docker exec "$created" docker-tun-status --local >&2 || true
    die '等待 TUN 和 SSH 就绪超时：上面是容器里的诊断'
fi
docker exec "$created" docker-tun-status
if [[ -n $pubkey ]]; then
    printf '%s\n' "${keys[0]}" | docker exec -i --user dev "$created" sh -eu -c '
        umask 077
        dir=/home/dev/.ssh
        mkdir -p "$dir"
        IFS= read -r key
        touch "$dir/authorized_keys"
        grep -qxF -- "$key" "$dir/authorized_keys" || printf "%s\n" "$key" >> "$dir/authorized_keys"
    '
fi
docker image tag "$built_image" "$image"
docker update --restart=always "$created" >/dev/null
created=
printf '部署完成。容器 %s，镜像 %s。\n' "$name" "$image"
printf '本机登录：docker exec -it --user dev %s bash\n' "$name"
[[ -z $pubkey ]] || printf '从局域网 SSH 登录：ssh -p %s dev@宿主机IP\n' "$ssh_port"
