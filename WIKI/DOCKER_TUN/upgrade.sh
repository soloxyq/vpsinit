#!/bin/bash
# Run on the Docker host. Replaces the scheme's own files in an existing container, and returns 0 only
# when the container then holds them and passes docker-tun-status. When the replacement fails, the files
# that passed before it go back. Where none did (a rollback from a container that was stopped or already
# failing) there is nothing to go back to: the requested files are installed all the same, and stay.
set -euo pipefail

usage() {
    cat <<'EOT'
用法：bash upgrade.sh [--check | --rollback 备份目录] [--name my-vscode-sandbox]
在 Docker 宿主机上把容器里的入口、策略、配置读取和诊断换成本目录的版本。镜像、端口、数据卷、
写层里的软件、SSH 主机密钥、sing-box 核心及其配置都不变。容器要停止再启动，其中的会话会断开。
返回 0 表示容器里已经是要装的文件，并且通过了 docker-tun-status（--check：检查通过）。
  --check     比较文件并在隔离容器里运行循环测试，不停止、不改动现有容器
  --rollback  放回某次升级之前备份的文件，容器停着也可以
EOT
}

die() { printf 'docker-tun: %s\n' "$*" >&2; exit 1; }

src=$(cd -- "$(dirname -- "$0")" && pwd)
self=$src/$(basename -- "$0")
name=my-vscode-sandbox
check_only=
rollback=
while (( $# )); do
    case $1 in
        --help|-h) usage; exit 0 ;;
        --check) check_only=1; shift ;;
        --name|--rollback)
            [[ -n ${2:-} ]] || die "$1 缺少参数"
            if [[ $1 == --name ]]; then name=$2; else rollback=$2; fi
            shift 2 ;;
        *) usage >&2; die "未知参数 $1" ;;
    esac
done
[[ -z $check_only || -z $rollback ]] || die '--check 与 --rollback 不能同时使用'
if [[ -n $rollback ]]; then
    [[ -d $rollback ]] || die "没有备份目录 $rollback"
    rollback=$(realpath -- "$rollback")
    [[ $rollback != *.partial ]] || die "$rollback 是没有复制完的备份，其中的文件可能不全，不能放回"
fi

files=(entrypoint.sh status.py config.py policy.py)
declare -A target=(
    [entrypoint.sh]=/usr/local/sbin/docker-tun-entrypoint
    [status.py]=/usr/local/bin/docker-tun-status
    [config.py]=/usr/local/lib/docker-tun/config.py
    [policy.py]=/usr/local/lib/docker-tun/policy.py
)
declare -A mode=([entrypoint.sh]=0755 [status.py]=0755 [config.py]=0644 [policy.py]=0644)
config=/etc/sing-box/docker-tun.json
# NAME-DATE: files that passed docker-tun-status in the container before they were replaced.
# NAME-DATE-unverified: files that did not, or that a stopped container held. Kept, and never offered.
# NAME-DATE.partial: an unfinished copy, likewise never offered.
backups=$HOME/docker-tun-backup

# As an archive with owner 0: root runs these, whatever docker cp would make of the owner of a host file.
# It is made before the container is stopped, so that nothing but docker is needed from then on.
pack() {
    local file rename=()
    for file in "${files[@]}"; do
        rename+=(--transform="s|^$file\$|${target[$file]#/}|")
    done
    tar -C "$1" --owner=0 --group=0 --numeric-owner "${rename[@]}" -cf "$1.tar" -- "${files[@]}"
}

put() { docker cp - "$name:/" <"$1.tar" >/dev/null; }

# The direct ranges in the policy of a revision, or in the entrypoint of one before 2026-11-30.
ranges() {
    python3 -I - "$1" <<'PY'
import pathlib
import re
import sys
text = ''.join(pathlib.Path(sys.argv[1], name).read_text(encoding='utf-8', errors='replace')
               for name in ('policy.py', 'entrypoint.sh'))
block = re.search(r'^(?:DIRECT_CIDRS = |direct_cidrs=)\(([^)]*)\)', re.sub('#.*', '', text), re.M)
if not block:
    sys.exit('docker-tun: 读不出 policy.py 或 entrypoint.sh 里的直连段')
print(*sorted(set(re.findall('[0-9.]+/[0-9]+', block[1]))))
PY
}

healthy() {
    # As in rebuild.sh, do not start another slow online check after about 90 seconds.
    local attempt start
    start=$(date +%s)
    for ((attempt=0; attempt<${1:-15}; attempt++)); do
        (( attempt == 0 || $(date +%s) - start < 90 )) || return 1
        ! docker exec "$name" docker-tun-status >/dev/null 2>&1 || return 0
        sleep 2
    done
    return 1
}

rollback_command() { printf 'bash %q --name %q --rollback %q' "$self" "$name" "$1"; }

# For a container that an upgrade may have been cut off in: the newest files that passed before one.
way_back() {
    local d='[0-9]' dir last=
    for dir in "$backups/$name"-$d$d$d$d$d$d$d${d}T$d$d$d$d$d${d}Z; do
        [[ ! -d $dir ]] || last=$dir
    done
    [[ -z $last ]] || printf '。若是上次升级被强行终止留下的，放回它的备份：%s' "$(rollback_command "$last")"
}

stage=$(mktemp -d)
swapping=       # set while the container may be stopped, or hold some files of each set
accepted=       # the files in the container passed docker-tun-status before they were replaced
started=        # the container has been started with the new files
backup=
say() { printf '%s\n' "$1" >&2; }
finish() {
    local rc=${1:-$?} keep what again state verb=start
    # From here on nothing ends this script early: no signal, and no message that nobody can read any more.
    trap '' HUP INT QUIT PIPE TERM
    trap - EXIT
    set +e
    # A docker client may handle a signal although it was started with it ignored. In a session of its own it
    # gets none from the terminal.
    docker() { setsid -w docker "$@"; }
    if [[ -n $swapping ]]; then
        if (( rc < 128 )); then
            say '替换没有完成。诊断和容器最近的日志：'
            docker exec "$name" docker-tun-status >&2
            docker logs --tail 30 "$name" >&2
        fi
        if [[ -n $accepted ]]; then
            keep=old what='替换之前的文件' again=$(rollback_command "$backup")
        else
            keep=new what="$rollback 里的文件" again=$(rollback_command "$rollback")
        fi
        if [[ $keep == new && -n $started ]]; then
            # In place and running. Whether they pass is known, unless the acceptance itself was cut off.
            if (( rc >= 128 )) && healthy; then state=passes; else state=fails; fi
        else
            say "正在装回$what…"
            # Starting a container that did not stop would leave the programs running that it has now.
            docker stop "$name" >/dev/null || verb=restart
            if ! put "$stage/$keep"; then
                state=incomplete
            elif ! docker "$verb" "$name" >/dev/null; then
                state=unstarted
            elif healthy; then
                state=passes
            else
                state=fails
            fi
        fi
        case $state in
            passes) say "容器里现在是$what，docker-tun-status 通过。" ;;
            fails) say "容器里现在是$what，已经启动，但 docker-tun-status 没有通过。查看：docker exec $name docker-tun-status" ;;
            incomplete) say "$what没有装回去，容器可能停着。再试一次：$again" ;;
            unstarted) say "$what已经装回去，但容器没有重新启动：它可能停着，也可能还在运行之前启动的程序。再试一次：docker restart $name" ;;
        esac
    fi
    rm -rf -- "$stage"
    exit "$rc"
}
trap finish EXIT
# Not "exit": a second signal, before finish has come to ignoring them, would then end the trap above at once.
# A terminal that goes away does send SIGHUP twice, the kernel once and the shell in it once.
trap 'finish 129' HUP
trap 'finish 130' INT
trap 'finish 131' QUIT
trap 'finish 141' PIPE
trap 'finish 143' TERM

exec 9<"$src"
flock -n 9 || die '另一个 upgrade.sh 或 rebuild.sh 还在进行，等它结束再运行'
setsid -w true || die '缺少 setsid（util-linux）'
docker info >/dev/null || die '当前用户无法访问 Docker daemon'
# One inspect: whether it runs, and whether Docker starts it again after its own or the host's restart
# (procedures in the README set --restart=no for a while, and one that was cut off leaves it so).
info=$(docker inspect -f '{{.State.Running}} {{.HostConfig.RestartPolicy.Name}}' "$name" 2>/dev/null) ||
    die "容器 $name 不存在"
read -r running restart <<< "$info"
case ${restart:-no} in
    always) ;;
    no) say "注意：容器 $name 的重启策略是 no，Docker 服务或宿主重启之后它不会自己启动。恢复：docker update --restart=always $name" ;;
    # unless-stopped comes back after such a restart, unless it was stopped by hand (docker stop) before.
    *) say "注意：容器 $name 的重启策略是 $restart，Docker 服务或宿主重启之后它不一定会自己启动（unless-stopped 被 docker stop 停过就不会）。恢复：docker update --restart=always $name" ;;
esac
[[ $running == true || -n $rollback ]] || die "容器 $name 没有运行，先 docker start $name 再升级$(way_back)"
mkdir "$stage/old" "$stage/new"
differs=
missing=
for file in "${files[@]}"; do
    install -m "${mode[$file]}" -- "${rollback:-$src}/$file" "$stage/new/$file"
    if docker cp "$name:${target[$file]}" "$stage/old/$file" >/dev/null; then
        chmod "${mode[$file]}" "$stage/old/$file"
        if cmp -s "$stage/old/$file" "$stage/new/$file"; then
            printf '相同  %s\n' "$file"
        else
            printf '不同  %s\n' "$file"
            differs=1
        fi
    elif [[ -n $rollback ]]; then       # an upgrade that was cut off may have left anything
        printf '读不到  %s\n' "$file"
        differs=1 missing=1
    else
        die "容器里没有 ${target[$file]}，不能原地升级，请按 README 重建"
    fi
done
if [[ -z $differs && $running == true ]]; then
    healthy 3 || die "容器 $name 里已经是 ${rollback:-$src} 的文件，但 docker-tun-status 没有通过$([[ -n $rollback ]] || way_back)"
    if [[ -z $check_only ]]; then
        printf '容器 %s 里的文件与 %s 相同，docker-tun-status 通过，不需要替换。\n' "$name" "${rollback:-$src}"
        exit 0
    fi
fi

if [[ -z $rollback ]]; then
    # The old revision's own acceptance first: a failure afterwards is then the new one's.
    docker exec "$name" docker-tun-status || die "现有容器没有通过 docker-tun-status，请先修复再升级$(way_back)"
    accepted=1
    docker cp "$name:$config" "$stage/new/docker-tun.json" >/dev/null || die "读不到容器里的 $config"
    python3 -I "$stage/new/config.py" "$stage/new/docker-tun.json" >/dev/null || die '新版本不接受容器里的 sing-box 配置'
    chmod 0644 "$stage/new/docker-tun.json"
    before=$(ranges "$stage/old")
    after=$(ranges "$stage/new")
    [[ $before == "$after" ]] ||
        die "直连段不同：容器里是 $before，新文件是 $after。upgrade.sh 不变更直连段，请按 README 重建镜像并替换容器（或先让两边的 DIRECT_CIDRS 一致再升级）"
    printf '在隔离容器里测试新文件…\n'
    bash "$src/tests/docker-cycle.sh" "$(docker inspect -f '{{.Image}}' "$name")" "$stage/new" 9<&- ||
        die '隔离测试没有通过，现有容器没有改动'
elif [[ $running == true ]] && healthy 3; then
    [[ -z $missing ]] ||
        die "容器通过了 docker-tun-status，却有文件读不出来，没有改动。可以重试；确实缺了文件时，先 docker stop $name 再放回"
    accepted=1
fi
if [[ -n $check_only ]]; then
    printf '检查通过，现有容器没有改动。\n'
    exit 0
fi

pack "$stage/new"
[[ -z $accepted ]] || pack "$stage/old"
backup=$backups/$name-$(date -u +%Y%m%dT%H%M%SZ)
[[ -n $accepted ]] || backup+=-unverified
mkdir -p -- "$backups"
mkdir -- "$backup.partial"
cp -pR -- "$stage/old/." "$backup.partial/"
find "$backup.partial" -exec sync -- {} +
mv -T -- "$backup.partial" "$backup"
sync -- "$backups"
if [[ -n $accepted ]]; then
    printf '替换之前的文件通过了验收，备份在 %s\n' "$backup"
else
    printf '容器停着，或者其中的文件没有通过验收：换下的文件只作留底，在 %s\n' "$backup"
fi

swapping=1
docker stop "$name" >/dev/null
put "$stage/new" || die '复制文件失败'
docker start "$name" >/dev/null
started=1
healthy || die 'docker-tun-status 没有通过'
swapping=
if [[ -n $accepted ]]; then
    printf '替换完成，docker-tun-status 通过。放回命令：%s\n' "$(rollback_command "$backup")"
else
    printf '替换完成，docker-tun-status 通过。\n'
fi
