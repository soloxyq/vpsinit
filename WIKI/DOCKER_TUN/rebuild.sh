#!/bin/bash
# Run on the Docker host. Rebuilds the image of a running container from the container itself (its write
# layer: software, accounts, SSH host keys, its own sing-box core and configuration) with this directory's
# four files, tests the image in an isolated container, and replaces the container with one created from it
# with the same settings. The old container keeps its name and restart policy until the new one passes
# docker-tun-status; a failure or a signal before then starts it again. After a success it is kept, stopped,
# for --rollback, which swaps the two back the same way.
set -euo pipefail

usage() {
    cat <<'EOT'
用法：bash rebuild.sh [--check] [--flatten] [--core 核心文件] [--name my-vscode-sandbox]
      bash rebuild.sh --rollback 旧容器名 [--name my-vscode-sandbox]
在 Docker 宿主机上以运行中的容器为基底重建镜像：保留写层里的软件、账号、SSH 主机密钥和容器自己的
sing-box 核心与配置，换上本目录的入口、策略、配置读取和诊断。新镜像在隔离容器里测试通过后，按原来的端口、
挂载、主机名和其他设置建一个新容器，停下旧容器、启动新容器；新容器通过 docker-tun-status 才接过名字和
重启策略，否则旧容器重新启动。旧容器改名停着保留。替换时容器里的会话都会断开，请在宿主机的 tmux 里运行。
返回 0 表示已经换成新容器并通过了 docker-tun-status。
  --check     只构建、测试新镜像并核对新容器的设置，不动现有容器和镜像标签（拍快照时容器同样暂停）
  --flatten   把快照压成单层，并清掉 /tmp 和 apt 缓存（多花几分钟，多占一份镜像的空间）
  --core      换用这个 sing-box 核心（例如 prepare-core.sh 生成的 bin/sing-box），不用容器里的
  --rollback  换回重建时留下的旧容器（同样先验收再接过名字），现在的容器改名停着保留
每次运行的输出都记在 ~/docker-tun-backup/ 下的日志里。
EOT
}

die() { printf 'docker-tun: %s\n' "$*" >&2; exit 1; }
say() { printf '%s\n' "$1" >&2; }
signalled() { printf '收到 SIG%s（Ctrl-C、终端断开或 kill）' "$(kill -l $(($1 - 128)))"; }
rollback_command() { printf 'bash %q --name %q --rollback %q' "$self" "$name" "$1"; }
policy_note() {
    case $1 in
        always) ;;
        no) say "注意：$name 的重启策略是 no，接替它的容器照旧，Docker 服务或宿主重启之后它不会自己启动。恢复：docker update --restart=always $name" ;;
        *) say "注意：$name 的重启策略是 $1，接替它的容器照旧，Docker 服务或宿主重启之后它不一定会自己启动。恢复：docker update --restart=always $name" ;;
    esac
}

src=$(cd -- "$(dirname -- "$0")" && pwd)
self=$src/$(basename -- "$0")
name=my-vscode-sandbox
repo=ubuntu22-dev-env-tun
check_only=
flatten=
rollback=
core=
while (( $# )); do
    case $1 in
        --help|-h) usage; exit 0 ;;
        --check) check_only=1; shift ;;
        --flatten) flatten=1; shift ;;
        --name|--rollback|--core)
            [[ -n ${2:-} ]] || die "$1 缺少参数"
            case $1 in --name) name=$2 ;; --rollback) rollback=$2 ;; *) core=$2 ;; esac
            shift 2 ;;
        *) usage >&2; die "未知参数 $1" ;;
    esac
done
[[ -z $rollback || -z $check_only$flatten$core ]] || die '--rollback 不能与 --check、--flatten、--core 同时使用'
[[ -z $core || -f $core ]] || die "没有核心文件 $core"
[[ $name =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] || die "容器名 $name 不合 Docker 的规则"
# The interrupted-rollback path also uses this argument as a record basename, before
# there is necessarily a container left under that name to inspect.
[[ -z $rollback || $rollback =~ ^[A-Za-z0-9][A-Za-z0-9_.-]*$ ]] ||
    die "$rollback 不是合法的容器名"
backups=$HOME/docker-tun-backup
stamp=$(date -u +%Y%m%dT%H%M%SZ)
old=$name-$stamp                    # the name the replaced container steps aside to
box=$name-new                       # the new container's name until it takes over

# Whether this runs in a terminal, which a hangup can take away; asked before the output goes through tee.
[[ -t 0 || -t 1 || -t 2 ]] && on_terminal=1 || on_terminal=
# Everything also goes to a log, written by processes that ignore the signals that end a terminal: a run whose
# terminal went away still leaves its outcome. Set up before the lock, which these processes must not hold.
mkdir -p -- "$backups"
log=$backups/$name-rebuild-$stamp.log
exec > >(trap '' HUP INT QUIT PIPE TERM TSTP TTOU; exec tee -a -- "$log") \
    2> >(trap '' HUP INT QUIT PIPE TERM TSTP TTOU; exec tee -a -- "$log" >&2)
# Kept for finish: a trap runs where the signal found the script, which may be inside "docker ... 2>/dev/null"
# (docker is a function during the swap), and what it says must not go there.
exec 7>&1 8>&2
say "日志：$log"

exec 9<"$src"
flock -n 9 || die '另一个 upgrade.sh 或 rebuild.sh 还在进行，等它结束再运行'
stage=$(mktemp -d)
# Read by the shell, so that docker inspect is parsed once and the same way everywhere.
cat > "$stage/tool.py" <<'PY'
"""Read docker inspect output for rebuild.sh. Runs on the host: Python 3.6, possibly in the C locale."""
import calendar
import datetime
import json
import re
import sys

# HostConfig keys that two containers made with the same options need not share, or that rebuild.sh sets.
UNCOMPARED = {'RestartPolicy', 'MaskedPaths', 'ReadonlyPaths', 'ConsoleSize'}
CONFIG = ('Env', 'User', 'WorkingDir', 'Entrypoint', 'Cmd', 'Volumes', 'Tty', 'OpenStdin', 'StdinOnce',
          'Hostname', 'Domainname', 'MacAddress', 'Labels', 'StopSignal', 'StopTimeout', 'ExposedPorts')


def fail(message):
    sys.stderr.flush()
    sys.stderr.buffer.write(('docker-tun: ' + message + '\n').encode('utf-8'))
    sys.exit(1)


def emit(text):
    sys.stdout.flush()
    sys.stdout.buffer.write(text.encode('utf-8'))


def load(path):
    if path == '-':
        data = json.loads(sys.stdin.buffer.read().decode('utf-8'))
    else:
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
    if isinstance(data, list):
        if len(data) != 1:
            fail('docker inspect 返回了 {} 个对象'.format(len(data)))
        data = data[0]
    return data


def blank(value):
    return value is None or (isinstance(value, (str, list, dict)) and not value)


def same(one, other):
    return one == other or blank(one) and blank(other)


def nul(items):
    emit(''.join(item + '\0' for item in items))


def restart(box):
    policy = box['HostConfig'].get('RestartPolicy') or {}
    name = policy.get('Name') or 'no'
    if name == 'on-failure' and policy.get('MaximumRetryCount'):
        name += ':{}'.format(policy['MaximumRetryCount'])
    return name


def facts(box):
    """ID, whether it runs, restart policy, sizes; refuses what a new container could not take over."""
    host = box['HostConfig']
    binds = {}
    for bind in host.get('Binds') or []:
        parts = bind.split(':')
        binds[parts[1] if len(parts) > 1 else parts[0]] = parts[0]
    problems = ['{} {}'.format(mount.get('Type'), mount.get('Destination'))
                for mount in box.get('Mounts') or []
                if binds.get(mount.get('Destination')) != mount.get('Name' if mount.get('Type') == 'volume' else 'Source')]
    if host.get('Mounts'):
        problems.append('--mount')
    # These cannot survive flags() and the new image's USER root. Reject them before
    # pausing the old container for a commit, keeping compare() as the final check.
    problems += ['HostConfig.' + key for key in ('Memory', 'NanoCpus', 'Ulimits') if host.get(key)]
    if box['Config'].get('User') not in ('', 'root'):
        problems.append('Config.User')
    networks = (box.get('NetworkSettings') or {}).get('Networks') or {}
    if len(networks) > 1:
        problems.append('networks ' + ' '.join(sorted(networks)))
    problems += ['fixed address in ' + net for net, value in networks.items() if value.get('IPAMConfig')]
    if problems:
        fail('新容器接不过去这些设置，请按 README 手工替换：' + '；'.join(problems))
    emit('{} {} {} {} {}\n'.format(box['Id'], str(box['State']['Running']).lower(), restart(box),
                                  box.get('SizeRw') or 0, box.get('SizeRootFs') or 0))


def aliases(box, canonical=None):
    """Explicit aliases on the single network. Older Engines also list the short container ID."""
    networks = (box.get('NetworkSettings') or {}).get('Networks') or {}
    own = {box.get('Id', '')[:12], box.get('Name', '').lstrip('/'), canonical or ''}
    return sorted({alias for endpoint in networks.values() for alias in endpoint.get('Aliases') or []
                   if alias and alias not in own})


def flags(box):
    """docker create options that give a new container the old one's settings, the restart policy aside."""
    host, config, out = box['HostConfig'], box['Config'], []
    if host.get('NetworkMode'):
        out += ['--network', host['NetworkMode']]
    for alias in aliases(box):
        out += ['--network-alias', alias]
    for key, flag in (('Dns', '--dns'), ('DnsOptions', '--dns-option'), ('DnsSearch', '--dns-search'),
                      ('ExtraHosts', '--add-host'), ('CapAdd', '--cap-add'), ('CapDrop', '--cap-drop'),
                      ('SecurityOpt', '--security-opt'), ('Binds', '--volume')):
        for value in host.get(key) or []:
            out += [flag, value]
    for device in host.get('Devices') or []:
        out += ['--device', '{PathOnHost}:{PathInContainer}:{CgroupPermissions}'.format(**device)]
    for key in sorted(host.get('Sysctls') or {}):
        out += ['--sysctl', '{}={}'.format(key, host['Sysctls'][key])]
    for port in sorted(host.get('PortBindings') or {}):
        for binding in host['PortBindings'][port] or []:
            address, number = binding.get('HostIp') or '', binding.get('HostPort') or ''
            if ':' in address:
                address = '[' + address + ']'
            if address:
                out += ['--publish', '{}:{}:{}'.format(address, number, port)]   # "ip::port": any host port
            else:
                out += ['--publish', '{}:{}'.format(number, port) if number else port]
    log = host.get('LogConfig') or {}
    if log.get('Type'):
        out += ['--log-driver', log['Type']]
        for key in sorted(log.get('Config') or {}):
            out += ['--log-opt', '{}={}'.format(key, log['Config'][key])]
    for key, flag in (('IpcMode', '--ipc'), ('CgroupnsMode', '--cgroupns'), ('PidMode', '--pid'),
                      ('UTSMode', '--uts'), ('UsernsMode', '--userns'), ('Runtime', '--runtime')):
        if host.get(key):
            out += [flag, host[key]]
    if host.get('ShmSize'):
        out += ['--shm-size', str(host['ShmSize'])]
    if host.get('Init') is not None:                    # null is the daemon's default, false a choice
        out.append('--init' if host['Init'] else '--init=false')
    for key, flag in (('Privileged', '--privileged'), ('PublishAllPorts', '--publish-all'),
                      ('ReadonlyRootfs', '--read-only')):
        if host.get(key):
            out.append(flag)
    for key, flag in (('Tty', '--tty'), ('OpenStdin', '--interactive')):
        if config.get(key):
            out.append(flag)
    # The hostname even where Docker chose it (the old ID): prompts and what is keyed on it stay the same.
    for key, flag in (('Hostname', '--hostname'), ('Domainname', '--domainname')):
        if config.get(key):
            out += [flag, config[key]]
    if config.get('StopTimeout') is not None:
        out += ['--stop-timeout', str(config['StopTimeout'])]
    nul(out)


def arguments(box):
    """What the old container was given after its image: the new image's own command is always empty."""
    nul(box['Config'].get('Cmd') or [])


def changes(box):
    """docker import --change options that carry the image settings an export leaves behind."""
    config, out = box['Config'], []
    lost = [key for key in ('StopSignal', 'OnBuild') if config.get(key)]
    if lost:
        fail('docker import 带不过去 {}，请不加 --flatten 重建'.format('、'.join(lost)))

    def quoted(text):                   # the builder expands $ and takes \ as an escape in these values
        if '\n' in text:
            fail('{!r} 含换行，写不进 docker import，请不加 --flatten 重建'.format(text))
        return '"{}"'.format(text.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$'))

    for entry in config.get('Env') or []:
        key, _, value = entry.partition('=')
        if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]*', key):
            fail('环境变量 {!r} 写不成 ENV，请不加 --flatten 重建'.format(key))
        out += ['--change', 'ENV {}={}'.format(key, quoted(value))]
    for key in sorted(config.get('Labels') or {}):
        out += ['--change', 'LABEL {}={}'.format(quoted(key), quoted(config['Labels'][key]))]
    for key, instruction in (('WorkingDir', 'WORKDIR'), ('User', 'USER')):
        if config.get(key):
            if re.search(r'[\s"$\\]', config[key]):
                fail('{} {!r} 写不进 docker import，请不加 --flatten 重建'.format(instruction, config[key]))
            out += ['--change', '{} {}'.format(instruction, config[key])]
    for port in sorted(config.get('ExposedPorts') or {}):
        out += ['--change', 'EXPOSE ' + port]
    if config.get('Volumes'):
        out += ['--change', 'VOLUME ' + json.dumps(sorted(config['Volumes']))]
    nul(out)


def mounts(box):
    return sorted((mount.get('Type'), mount.get('Name') or mount.get('Source'), mount.get('Destination'),
                   mount.get('RW'), mount.get('Propagation')) for mount in box.get('Mounts') or [])


def compare(old, new, image):
    """Whether the new container has everything of the old one but its image, name and restart policy."""
    differences = []
    if new.get('Image') != image:
        differences.append('镜像 {} 不是刚构建的 {}'.format(new.get('Image'), image))
    for part, keys in (('HostConfig', sorted((set(old['HostConfig']) | set(new['HostConfig'])) - UNCOMPARED)),
                       ('Config', CONFIG)):
        for key in keys:
            one, other = old[part].get(key), new[part].get(key)
            if part == 'Config' and key == 'User' and {one, other} <= {'', 'root'}:
                continue
            if not same(one, other):
                differences.append('{}.{}：旧 {} 新 {}'.format(part, key, json.dumps(one), json.dumps(other)))
    if mounts(old) != mounts(new):
        differences.append('挂载：旧 {} 新 {}'.format(mounts(old), mounts(new)))
    networks = [sorted(((box.get('NetworkSettings') or {}).get('Networks') or {})) for box in (old, new)]
    if networks[0] != networks[1]:
        differences.append('网络：旧 {} 新 {}'.format(*networks))
    canonical = old.get('Name', '').lstrip('/')
    if aliases(old, canonical) != aliases(new, canonical):
        differences.append('网络别名：旧 {} 新 {}'.format(aliases(old, canonical), aliases(new, canonical)))
    if differences:
        fail('新容器的设置与旧容器不同，没有替换：\n  ' + '\n  '.join(differences))


def state(box):
    emit('{} {} {} {}\n'.format(box['Id'], box['Name'].lstrip('/'), str(box['State']['Running']).lower(),
                                restart(box)))


def addresses(box):
    networks = (box.get('NetworkSettings') or {}).get('Networks') or {}
    emit(''.join(value['IPAddress'] + '\n' for value in networks.values() if value.get('IPAddress')))


def moment(text):
    """A time as Docker reports it (RFC 3339), in seconds since the epoch and in words (UTC); None for its zero."""
    match = re.match(r'(\d{4}-\d\d-\d\d)T(\d\d:\d\d:\d\d)(?:\.\d+)?(Z|([+-])(\d\d):(\d\d))?$', text or '')
    if not match or match.group(1) <= '0001-01-01':
        return None
    when = datetime.datetime.strptime(match.group(1) + ' ' + match.group(2), '%Y-%m-%d %H:%M:%S')
    if match.group(4):
        offset = datetime.timedelta(hours=int(match.group(5)), minutes=int(match.group(6)))
        when = when - offset if match.group(4) == '+' else when + offset
    return '{} {} UTC'.format(calendar.timegm(when.timetuple()), when.strftime('%Y-%m-%d %H:%M:%S'))


def finished(box):
    """When the container last stopped; nothing if it never ran."""
    told = moment(box['State'].get('FinishedAt'))
    if told:
        emit(told + '\n')


def started(box):
    """When the container last started; nothing if it never ran."""
    told = moment(box['State'].get('StartedAt'))
    if told:
        emit(told + '\n')


def created(item):
    """When the image was made."""
    told = moment(item.get('Created'))
    if told:
        emit(told + '\n')


def stamp(text):
    """The time in the name of a kept container (20261207T000001Z), as moment gives a time."""
    when = datetime.datetime.strptime(text, '%Y%m%dT%H%M%SZ')
    emit('{} {} UTC\n'.format(calendar.timegm(when.timetuple()), when.strftime('%Y-%m-%d %H:%M:%S')))


def layers(item):
    emit('{}\n'.format(len((item.get('RootFS') or {}).get('Layers') or [])))


def field(box, *path):
    for key in path:
        box = box[key]
    emit('{}\n'.format(box))


if __name__ == '__main__':
    command, paths = sys.argv[1], sys.argv[2:]
    if command == 'compare':
        compare(load(paths[0]), load(paths[1]), paths[2])
    elif command == 'field':
        field(load(paths[0]), *paths[1:])
    elif command == 'stamp':
        stamp(paths[0])
    else:
        {'facts': facts, 'flags': flags, 'cmd': arguments, 'changes': changes, 'state': state,
         'addresses': addresses, 'finished': finished, 'started': started, 'created': created,
         'layers': layers}[command](load(paths[0]))
PY

tool() { python3 -I "$stage/tool.py" "$@"; }

# What the old container and the new image must agree on. Not the files of the scheme (they change), but what
# a rebuild must keep and what colleagues may change while it runs: SSH host keys, accounts and passwords, sudo
# rights, the sshd configuration, crontabs, installed packages, the proxy's configuration and core; and what a
# flattening could lose.
facts_script='sum() { cat "$@" 2>/dev/null | sha256sum | cut -c1-64; }
for key in /etc/ssh/ssh_host_*_key.pub; do [ ! -e "$key" ] || printf "key %s\n" "$(cat "$key")"; done
printf "accounts %s\n" "$(sum /etc/passwd /etc/shadow /etc/group /etc/gshadow)"
printf "sudo %s\n" "$(sum /etc/sudoers /etc/sudoers.d/*)"
printf "sshd %s\n" "$(sum /etc/ssh/sshd_config /etc/ssh/sshd_config.d/*)"
printf "cron %s\n" "$(sum /etc/crontab /etc/cron.d/* /var/spool/cron/crontabs/*)"
printf "packages %s\n" "$(sum /var/lib/dpkg/status)"
printf "proxy %s\n" "$(sum /etc/sing-box/docker-tun.json)"
printf "core %s\n" "$(sum /usr/local/bin/sing-box)"
printf "tmp %s\n" "$(stat -c %a /tmp)"
printf "ping %s\n" "$(getcap /usr/bin/ping 2>/dev/null)"'
# Files the old container changed after the snapshot ($1, seconds since the epoch), outside the home directory
# and what is meant to change: they stay behind in it. Mount points (the home directory, Docker's own files)
# are left out. Ends with #end; #incomplete before it where find met errors.
changed_script='{ find / -xdev \( -path /proc -o -path /sys -o -path /dev -o -path /run -o -path /tmp -o -path /var/tmp -o -path /var/log -o -path /var/cache \) -prune -o -newerct "@$1" -print || echo "#incomplete"; } | grep -vxF "$(awk "{print \$5}" /proc/self/mountinfo | sed "s/\\\\\\\\040/ /g")"; echo "#end"'

# Files outside the mounts that carry extended attributes besides security.capability, the one a commit or an
# export keeps: "acl PATH NAMES" for POSIX ACLs, which a rebuild would drop with the permissions they give,
# "xattr PATH NAMES" for the rest. Under the directory in argv[1].
xattr_script='import json, os, re, sys
def unescape(field):
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), field)
mounts = {unescape(line.split()[4]) for line in open("/proc/self/mountinfo")} - {"/"}
top = sys.argv[1]
def check(path):
    try:
        names = [n for n in os.listxattr(path, follow_symlinks=False) if n != "security.capability"]
    except OSError:
        return
    if names:
        kind = "acl" if any(n.startswith("system.posix_acl_") for n in names) else "xattr"
        print(kind, json.dumps(path), ",".join(names))
check(top)
for parent, dirs, files in os.walk(top):
    dirs[:] = [d for d in dirs if os.path.join(parent, d) not in mounts]
    for entry in dirs + files:
        path = os.path.join(parent, entry)
        if path not in mounts:
            check(path)'

old_id=             # the container to rebuild, by ID: names change during the swap
image=              # the new image, by ID
policy=             # the restart policy of the container that holds the name, for the one that takes it over
scratch=()          # tags of intermediate images, removed at the end whatever happens
flat_box=           # the container that a flattening exports
creating=           # set before the new container is made under $box; it is removed unless it takes over
# The swap: from_id holds the name and keeps it, and its policy, until to_id has passed docker-tun-status.
from_id=
from_running=       # whether from_id ran before the swap: a put-back starts it again only then
to_id=
to_name=            # the name to_id goes back to after a failure; empty for a new container
label=              # what to_id is, in messages
swapping=           # each set before its step, so that one that was cut off is undone too
ran=
settled=
retiring=           # from when the container taking the name may hold what from_id lacks, in seconds and in words
to_ran=             # when to_id stood aside, where it ran after that: what it changed since, from_id lacks
window=             # the changes of from_id this swap listed: from when, in seconds (- where not known), and
                    # whether whole and kept (or none found): listed, else unlisted
said=               # what a rollback says at its end of what from_id changed: recorded too, for it run again
to_running=         # whether to_id ran before the swap (a kept container): a put-back leaves it running then
retired_file=       # where that is recorded for a later rollback: written at the settle, dropped if it fails
kept_list=          # the listing of changes, saved before the swap; finish drops it unless the swap settled
running_kept=()     # containers kept by earlier rebuilds that run now, and so hold the ports
# The facts printed by a command, less the core's where --core replaces it.
facts_of() {
    "$@" > "$stage/facts" || return 1
    if [[ -n $core ]]; then grep -v '^core ' "$stage/facts"; else cat -- "$stage/facts"; fi
}
# What container $1 changed since $2 (seconds since the epoch), into $stage/changed. listing: complete, partial
# where find met errors, or empty where nothing could be listed.
list_changes() {
    listing=
    : > "$stage/changed"
    docker exec "$1" /bin/sh -c "$changed_script" sh "$2" > "$stage/listing" 2>/dev/null || return 0
    listed=$(date -u '+%Y-%m-%d %H:%M:%S UTC')
    [[ $(tail -n 1 -- "$stage/listing") == '#end' ]] || return 0
    grep -vx -e '#end' -e '#incomplete' -- "$stage/listing" > "$stage/changed" || true
    if grep -qx -- '#incomplete' "$stage/listing"; then listing=partial; else listing=complete; fi
}
# Saves what list_changes found before the swap, so that a run cut off by kill -9 or a power cut leaves it too, and
# its log says where.
keep_changes() {
    [[ -n $listing && -s $stage/changed ]] || return 0
    cp -- "$stage/changed" "$backups/$old.changed" || return 0
    kept_list=$backups/$old.changed
    sync -- "$kept_list" "$backups" 2>/dev/null || true
    printf '找到 %s 个文件或目录，清单先存为 %s（替换没有完成会删掉）。\n' "$(wc -l < "$stage/changed")" "$kept_list"
}
# The kept container that stood aside last, as the swaps recorded it: the newest $name-TIME.retired named later than
# $2 (a time as in such names; any where empty) whose ID is that of the container so named now and, where $1 is
# given, whose record names $1 as the container that took the name from it. Empty if there is none.
stood_aside() {
    local record box from to found=
    for record in "$backups/$name-"*.retired; do
        box=${record##*/}
        box=${box%.retired}
        [[ $box =~ ^"$name"-[0-9]{8}T[0-9]{6}Z$ && ${box#"$name-"} > ${2:-} ]] || continue
        from= to=
        { { read -r from _; read -r to; } < "$record"; } 2>/dev/null || true
        [[ -n $from && ( -z $1 || $to == "$1" ) ]] || continue
        [[ $(docker container inspect -- "$box" 2>/dev/null | tool state - 2>/dev/null) == "$from "* ]] || continue
        found=$box
    done
    printf '%s' "$found"
}
# The earliest time container $1 gave way to container $2, as the records of the swaps say, in seconds and in words;
# empty if they never did. With $3, the earliest time $2 had stood aside before such a swap, where it ran after that:
# what it changed since then, $1 lacks.
handed_over() {
    local record from since text to ran ran_text found=
    for record in "$backups/$name-"*.retired "$backups/$name-"*.returned; do
        from= since= text= to= ran= ran_text=
        { { read -r from since text; read -r to; read -r ran ran_text; } < "$record"; } 2>/dev/null || true
        [[ -n $from && $from == "$1" && $to == "$2" ]] || continue
        [[ -z ${3:-} ]] || since=$ran text=$ran_text
        [[ $since =~ ^[0-9]+$ && -n $text ]] || continue
        [[ -n $found ]] && (( ${found%% *} <= since )) || found="$since $text"
    done
    printf '%s' "$found"
}
# When kept container $1 (ID $2) stood aside, in seconds and in words: as the swap recorded it, else the time in its
# name, a little earlier.
aside_of() {
    local id= since= text=
    { read -r id since text < "$backups/$1.retired"; } 2>/dev/null || true
    if [[ $id == "$2" && $since =~ ^[0-9]+$ && -n $text ]]; then
        printf '%s %s\n' "$since" "$text"
    else
        tool stamp "${1#"$name-"}"
    fi
}
# What running kept container $1 (ID $2) changed outside the home directory since it stood aside, which $name lacks:
# a sentence, the listing saved as $backups/$1.ran.changed; nothing where it cannot be listed.
ran_note() {
    local aside
    aside=$(aside_of "$1" "$2" 2>/dev/null) || return 0
    list_changes "$2" "${aside%% *}"
    [[ -n $listing ]] || return 0
    if [[ ! -s $stage/changed ]]; then
        [[ $listing != complete ]] || printf '它自 %s 起在家目录以外没有改过文件。' "${aside#* }"
        return 0
    fi
    printf '它自 %s 起在家目录以外改过 %s 个文件或目录，%s 里没有' "${aside#* }" "$(wc -l < "$stage/changed")" "$name"
    ! cp -- "$stage/changed" "$backups/$1.ran.changed" 2>/dev/null || printf '，清单：%s' "$backups/$1.ran.changed"
    [[ $listing != partial ]] || printf '（find 报了错，可能不全）'
    printf '。'
}
# A kept container that runs while $name does not ($1 says how $name is): a rollback cut off by kill -9 leaves it so,
# holding the ports and maybe serving since.
kept_note() {
    local other id use way former
    for other in "${running_kept[@]}"; do
        id=$(docker container inspect -- "$other" 2>/dev/null | tool state - 2>/dev/null) || id=
        id=${id%% *}
        use= way=
        if [[ $other != "$name-failed-"* && -n $id ]]; then
            use=$(ran_note "$other" "$id")
            if [[ $1 == 不存在 ]]; then
                way="要用它：$(rollback_command "$other")（$name 不存在，它直接接过名字）；"
            else
                way="要用它：$(rollback_command "$other")（通过 docker-tun-status 才接过名字，不通过时照旧以原名运行）；"
            fi
        fi
        if [[ $1 != 不存在 ]]; then
            way+="要用现在的 $name：先 docker stop $other，再 docker start $name"
        elif [[ -n $id ]] && former=$(stood_aside "$id" "${other#"$name-"}") && [[ -n $former ]]; then
            way+="要回到换回之前的 $former：先 docker stop $other，再 $(rollback_command "$former")"
        else
            way+="不用它：先 docker stop $other，再用 --rollback 换上别的保留容器（docker ps -a --filter name=$name- 查看）"
        fi
        die "容器 $name $1，以前重建留下的 $other 却在运行，占着端口，可能正替 $name 服务（上次换回被 kill -9 打断时会这样）。$use$way"
    done
}
# Before a rollback to kept container $1, $name not running: a kept container that runs holds the ports $1 needs,
# maybe serving. What to do instead.
kept_in_the_way() {
    local other use changed other_id
    for other in "${running_kept[@]}"; do
        [[ $other != "$1" ]] || continue
        use= changed=
        if [[ $other != "$name-failed-"* ]]; then
            use="；要改用它：$(rollback_command "$other")"
            other_id=$(docker container inspect -- "$other" 2>/dev/null | tool state - 2>/dev/null) || other_id=
            [[ -z $other_id ]] || changed=$(ran_note "$other" "${other_id%% *}")
        fi
        die "以前重建留下的 $other 在运行，占着端口，可能正替 $name 服务（上次换回被 kill -9 打断时会这样）。${changed}要换回 $1：先 docker stop $other，再运行本命令$use"
    done
}
# Container $1, $name now as $2 says, did not pass docker-tun-status: what to do, as Docker reports it now. $3: its
# image, for :checked.
not_healthy() {
    local state
    state=$(docker container inspect -- "$1" 2>/dev/null | tool state - 2>/dev/null) || state=
    [[ -n $state && $state != *" true "* ]] ||
        die "$2在运行，但 docker-tun-status 没有通过：docker exec $name docker-tun-status；通过之后 docker tag ${3#sha256:} $repo:checked"
    die "$2启动后又停了下来，没有通过 docker-tun-status。原因见 docker logs --tail 50 $name。刚启动时 docker-tun-status 可能要过一会儿才通过。再试：docker start $name && docker exec $name docker-tun-status && docker tag ${3#sha256:} $repo:checked"
}
# What was listed when container $1 gave way before to container $3, now $2 (it came back since): not in that one
# then, and likely not now either; or, where that was not listed whole, or not kept, that it changed more then, and
# where that run's output is (a listing not kept is in it). Not what was listed when it gave way to another: $3 may be
# made from it since. A record still .retired is that of a rollback that brought $1 back and was cut off before its
# end. What changed since $4 (seconds) on is in the listing above, as that listing is whole ($4 is empty where it is
# not): a time listed from then or later, it holds.
earlier_listings() {
    local record gave_id text to start status stamp
    for record in "$backups/$name-"*.retired "$backups/$name-"*.returned; do
        gave_id= text= to= start= status=
        { { read -r gave_id _ text; read -r to; read -r _; read -r start status; } < "$record"; } 2>/dev/null || true
        [[ -n $gave_id && $gave_id == "$1" && $to == "$3" ]] || continue
        [[ -z ${4:-} || ! $start =~ ^[0-9]+$ ]] || (( start < $4 )) || continue
        stamp=${record##*/"$name-"}
        if [[ -s ${record%.*}.changed ]]; then
            printf '换下的容器以前也换下过，那时列出的改动 %s 里多半也没有：%s%s\n' "$2" "${record%.*}.changed" \
                "$([[ $status == listed ]] || printf '（那次的清单可能不全）')"
        elif [[ $status != listed ]]; then
            printf '换下的容器以前%s也换下过，那次没有列全或没能存下它改过的文件（那次运行的输出在 %s），那之前它的一些改动 %s 里多半也没有。\n' \
                "${text:+（$text）}" "$backups/$name-rebuild-${stamp%.*}.log" "$2"
        fi
    done
}
# The records of container $1 still .retired, but for that of its standing aside as $2: a rollback that brought it
# back was cut off before its end, and it has stood aside again since. They have served, as at the end of that
# rollback. A run that changed nothing (--check, or one that stopped short) leaves them: the same rollback run again
# finishes it.
served() {
    local record id
    for record in "$backups/$name-"*.retired; do
        [[ $record != "$backups/$2.retired" ]] || continue
        { read -r id _ < "$record"; } 2>/dev/null || continue
        [[ $id != "$1" ]] || mv -f -- "$record" "${record%.retired}.returned" 2>/dev/null || true
    done
}
# For a rollback run again (to finish one cut off, or after it was done): kept container $1 gave way in that one.
# Where it is, the way back, and what that rollback said at its end of what it changed, as it recorded before the
# names changed: whether it listed that, and where, or why not.
aside_note() {
    printf '换下的容器停着保留：%s。再换回去：%s\n' "$1" "$(rollback_command "$1")"
    tail -n +5 -- "$backups/$1.retired" 2>/dev/null || true
}
# At the end of a rollback cut off after it set a container aside, finished now: that one has stood aside again, so
# its records from before have served; where it is, and the way back.
set_aside() {
    local id=
    [[ -n $former ]] || return 0
    { read -r id _ < "$backups/$former.retired"; } 2>/dev/null || true
    [[ -z $id ]] || served "$id" "$former"
    aside_note "$former"
}
# Says what list_changes found: $1 is whose changes and since when, $2 the container that does not have them.
report_changes() {
    local outside='（不算 /tmp、/var/tmp、/run、/var/log、/var/cache）'
    if [[ -z $listing ]]; then
        printf '没能列出%s在家目录以外改过的文件；改过的话，%s里没有这些改动。\n' "$1" "$2"
        return
    fi
    if [[ ! -s $stage/changed && $listing == complete ]]; then
        printf '%s在家目录以外没有改过文件%s。\n' "$1" "$outside"
    elif [[ ! -s $stage/changed ]]; then
        printf '没有找到%s在家目录以外改过的文件%s，但 find 中途报了错，可能有漏掉的。\n' "$1" "$outside"
    elif [[ -n $kept_list ]]; then
        printf '%s在家目录以外改过 %s 个文件或目录%s，%s里没有这些改动，清单：%s\n' \
            "$1" "$(wc -l < "$stage/changed")" "$outside" "$2" "$kept_list"
        [[ $listing != partial ]] || printf '列这些文件时 find 报了错，清单可能不全。\n'
    else
        printf '注意：清单没能存进 %s，下面直接列出（最多 200 项）\n' "$backups/$old.changed"
        printf '%s在家目录以外改过 %s 个文件或目录%s，%s里没有这些改动：\n' \
            "$1" "$(wc -l < "$stage/changed")" "$outside" "$2"
        awk 'NR <= 200' "$stage/changed"
        [[ $listing != partial ]] || printf '列这些文件时 find 报了错，清单可能不全。\n'
    fi
    printf '清单截至 %s；此后到容器停下之间（通常几秒）的改动没有列出。\n' "$listed"
}
# What a rollback says at its end of what the container it sets aside changed since $since: the listing made before
# the swap, or why there is none; then what was listed, or not, when that one gave way before to the container it
# brings back. Said after the swap, and again by that rollback run again: the one brought back is $name then.
changes_said() {
    if [[ -n $remade ]]; then
        printf '%s（%s）之后又重建过（换下的容器的镜像建于 %s），按改动时间列出的清单会把重建时重新解包的文件都算进去，没有列出换下的容器改过的文件。\n' \
            "$since_text" "$since_said" "$remade"
    elif [[ $from_running == true && -n $since ]]; then
        report_changes "自 $since_text（$since_said）起，换下的容器" "$name "
    elif [[ $from_running == true && -n $restarted ]]; then
        printf '%s 先前退下之后又启动过（最近一次在 %s），读不出它是什么时候退下的，没有列出换下的容器改过的文件。\n' \
            "$name" "$restarted"
    elif [[ $from_running == true ]]; then
        printf '读不出 %s 换上之前是什么时候停下的，没有列出换下的容器改过的文件。\n' "$name"
    else
        printf '换下的容器之前没有运行，没有列出它改过的文件；先前的换回若在停下它之后被 kill -9 打断，那次列出的清单在 %s，以那次运行的时间命名。\n' \
            "$backups"
    fi
    earlier_listings "$from_id" "$name" "$back_id" "$listed_since"
}
# Whether docker-tun-status passes in container $1: up to 15 tries 2 seconds apart, and none begun after about 90
# seconds, as a try whose probes all time out takes some 20 seconds of its own.
healthy() {
    local attempt start
    start=$(date +%s)
    for ((attempt=0; attempt<15; attempt++)); do
        ! docker exec "$1" docker-tun-status >/dev/null 2>&1 || return 0
        (( $(date +%s) - start < 90 )) || return 1
        sleep 2
    done
    return 1
}

swap() {
    # For a later rollback to from_id: from when the container taking the name may hold what from_id lacks. That is
    # when from_id stops: now, or as Docker reported it if it already had. Docker's own stop time of from_id would
    # move whenever it runs again (a rollback that failed, a look inside). Read before anything is touched. Where
    # to_id ran after it stood aside (a rollback run again after kill -9, a kept container started by hand), what it
    # changed since then from_id lacks too: the record says so apart, for a rollback from to_id only.
    if [[ $from_running == true ]]; then
        read -r retiring <<< "$(date -u '+%s %Y-%m-%d %H:%M:%S UTC')"
    else
        retiring=$(tool finished "$stage/old.json" 2>/dev/null) || retiring=
    fi
    # From here on each docker call runs in a session of its own and completes: a Ctrl-C or a hangup reaches
    # only this script, which acts on it once the call in progress has returned. A stop cut off in the client
    # would go on in the daemon, after the put-back had started the container again.
    # A Ctrl-Z would leave both stopped, or the new one running under no name, until fg.
    trap '' TSTP
    docker() { setsid -w docker "$@"; }
    swapping=1
    docker stop "$from_id" >/dev/null
    ran=1
    docker start "$to_id" >/dev/null
    healthy "$to_id" || die "${label}（${to_id:0:12}）没有通过 docker-tun-status"
    # Accepted. The rest takes moments and is not interrupted; a step that fails still puts everything back. The
    # old container gives up its policy first: cut off by kill -9 later on, it is not started with the new one.
    trap '' HUP INT QUIT PIPE TERM
    # The record for a later rollback to from_id, written before the names change, so that a run cut off among them
    # leaves it too: its ID and that time (none where it is not known); the container that takes the name; when that
    # one stood aside, where it ran after that; what of the changes of from_id was listed; then what a rollback says
    # at its end of what from_id changed, for the same rollback run again. It is .retiring till from_id bears its
    # name: one left by a run cut off before then names no container that stood aside, and the next run drops it.
    if { { printf '%s %s\n%s\n%s\n%s\n' "$from_id" "$retiring" "$to_id" "$to_ran" "$window" &&
           { [[ -z $said ]] || printf '%s\n' "$said"; }; } > "$backups/$old.retiring"; } 2>/dev/null; then
        retired_file=$backups/$old.retiring
        sync -- "$retired_file" "$backups" 2>/dev/null || true
    else
        say "注意：没能记下旧容器退下的时刻（$backups/$old.retired）。换回它时，按它最后停下的时间列改动"
    fi
    docker update --restart=no "$from_id" >/dev/null
    docker rename "$from_id" "$old"
    if [[ -n $retired_file ]] && mv -f -- "$retired_file" "$backups/$old.retired" 2>/dev/null; then
        retired_file=$backups/$old.retired
        sync -- "$backups" 2>/dev/null || true
    fi
    docker rename "$to_id" "$name"
    docker update --restart="$policy" "$to_id" >/dev/null
    settled=1
    set +e                              # done: what follows only reports
    served "$from_id" "$old"
}

# Puts from_id back: under the name, with its policy, running if it ran before. A new container that ran is
# kept, stopped, for its logs; a container kept from an earlier rebuild goes back to its own name. Ends with
# what Docker now reports and, where that is not the state before the swap, the commands that would make it so.
put_back() {
    local rc=$1 kept= fix= from_state now running restart_now to_state
    if (( rc >= 128 )); then
        say "$(signalled "$rc")，替换没有完成。"
    elif [[ -n $ran ]]; then
        say "${label}（${to_id:0:12}）的诊断和最近的日志："
        docker exec "$to_id" docker-tun-status >&2
        docker logs --tail 30 "$to_id" >&2
    fi
    say "正在换回原来的 $name…"
    if [[ -n $ran ]]; then
        docker update --restart=no "$to_id" >/dev/null
        # A kept container that ran before goes on running: it may be what serves (a rollback cut off by kill -9
        # leaves it so, and someone may have started it).
        [[ $to_running == true ]] || docker stop "$to_id" >/dev/null
    fi
    if [[ -n $to_name ]]; then
        docker rename "$to_id" "$to_name" 2>/dev/null       # where the settle had given it the name
    elif [[ -n $ran ]]; then
        kept=$name-failed-$stamp
        docker rename "$to_id" "$kept" || kept=${to_id:0:12}
    else
        docker rm -f "$to_id" >/dev/null
    fi
    docker rename "$from_id" "$name" 2>/dev/null             # where the settle had renamed it
    docker update --restart="$policy" "$from_id" >/dev/null
    if [[ $from_running == true ]]; then
        docker stop "$from_id" >/dev/null 2>&1                 # waits for a stop that is still under way
        docker start "$from_id" >/dev/null
    fi
    if ! from_state=$(docker container inspect -- "$from_id" 2>/dev/null | tool state - 2>/dev/null); then
        say "读不出容器 ${from_id:0:12} 现在的状态，请用 docker ps -a --filter name=$name 核对：它应叫 $name、重启策略 $policy$([[ $from_running != true ]] || printf '、在运行')"
        return
    fi
    read -r _ now running restart_now <<< "$from_state"
    to_state=$(docker container inspect -- "$to_id" 2>/dev/null | tool state - 2>/dev/null) || to_state=
    [[ $to_running == true || $to_state != *" true "* ]] || fix+="docker stop ${to_id:0:12} && "
    [[ -z $to_state || $to_state == *" no" ]] || fix+="docker update --restart=no ${to_id:0:12} && "
    if [[ $now != "$name" ]]; then
        [[ $to_state != *" $name "* ]] || fix+="docker rename ${to_id:0:12} ${to_name:-$name-failed-$stamp} && "
        fix+="docker rename ${from_id:0:12} $name && "
    fi
    [[ $restart_now == "$policy" ]] || fix+="docker update --restart=$policy ${from_id:0:12} && "
    [[ $from_running != true || $running == true ]] || fix+="docker start ${from_id:0:12} && "
    if [[ -n $fix ]]; then
        say "没能完全换回。请执行：${fix% && }"
    elif [[ $from_running == true ]] && ! healthy "$from_id"; then
        say "原来的 $name 已经回来并在运行，但 docker-tun-status 没有通过：docker exec $name docker-tun-status"
    elif [[ $from_running == true ]]; then
        say "原来的 $name 已经回来，在运行，docker-tun-status 通过，重启策略 $policy。"
    else
        say "原来的 $name 已经回来，和换之前一样停着，重启策略 $policy。"
    fi
    if [[ $to_running == true && $to_state == *" true "* ]]; then
        say "$to_name 没有接过名字，和换之前一样在运行，仍叫 $to_name，重启策略 no。"
    elif [[ $to_running == true && -n $to_state ]]; then
        say "注意：$to_name 换之前在运行，验收时停了下来$([[ $from_running == true ]] || printf '，现在没有容器在服务')。要它照旧运行：docker start ${to_id:0:12}$([[ $from_running == true ]] || printf '；要用原来的 %s：docker start %s' "$name" "$name")"
    fi
    if [[ -n $kept ]] && (( rc >= 128 )); then
        say "没有验收完的${label}停着保留：$kept（不需要时 docker rm $kept）"
    elif [[ -n $kept ]]; then
        say "${label}停着留作诊断：$kept（不需要时 docker rm $kept）"
    fi
}

# A lone rollback, or the finish of one cut off, that a step failed: what Docker reports now (a step may have been
# done and still failed), and the commands that would finish it; first, where the rollback cut off set a container
# aside, where that is and the way back, as none may serve. Returns where nothing is missing.
lone_left() {
    local state now running restart_now fix=
    if ! state=$(docker container inspect -- "$back_id" 2>/dev/null | tool state - 2>/dev/null); then
        [[ -z $former ]] || aside_note "$former"
        die "没能把 $back_name 换成 $name，也读不出容器 ${back_id:0:12} 现在的状态。请用 docker ps -a --filter name=$name 核对：它应叫 $name、重启策略 $policy、在运行；docker exec $name docker-tun-status 通过之后 docker tag ${back_image#sha256:} $repo:checked"
    fi
    read -r _ now running restart_now <<< "$state"
    [[ $now == "$name" ]] || fix+="docker rename ${back_id:0:12} $name && "
    [[ $restart_now == "$policy" ]] || fix+="docker update --restart=$policy $name && "
    [[ $running == true ]] || fix+="docker start $name && "
    [[ -n $fix ]] || return 0
    [[ -z $former ]] || aside_note "$former"
    die "没能把 $back_name 完全换成 $name（它现在名为 $now、重启策略 $restart_now、$([[ $running == true ]] && printf 在运行 || printf 停着)）。刚启动时 docker-tun-status 可能要过一会儿才通过。请执行：${fix}docker exec $name docker-tun-status && docker tag ${back_image#sha256:} $repo:checked"
}

finish() {
    local rc=${1:-$?}
    # From here on nothing ends this script early: no signal, and no message that nobody can read any more.
    trap '' HUP INT QUIT PIPE TERM
    trap - EXIT
    exec 1>&7 2>&8
    set +e
    docker() { setsid -w docker "$@"; }
    [[ -z $swapping || -n $settled ]] || put_back "$rc"
    [[ -z $kept_list || -n $settled ]] || rm -f -- "$kept_list"
    [[ -z $retired_file || -n $settled ]] || rm -f -- "$retired_file"
    # A new container that did not take over: --check, or a run that stopped before the swap.
    [[ -n $swapping || -z $creating ]] || docker rm -f "$box" >/dev/null 2>&1
    [[ -z $flat_box ]] || docker rm -f "$flat_box" >/dev/null 2>&1
    (( ${#scratch[@]} == 0 )) || docker image rm "${scratch[@]}" >/dev/null 2>&1
    [[ -n $swapping ]] || (( rc < 128 )) || say "$(signalled "$rc")，停了下来，现有容器没有改动。"
    rm -rf -- "$stage"
    exit "$rc"
}
trap finish EXIT
# Not "exit": a second signal, before finish has come to ignoring them, would then end the trap above at once.
trap 'finish 129' HUP
trap 'finish 130' INT
trap 'finish 131' QUIT
trap 'finish 141' PIPE
trap 'finish 143' TERM

setsid -w true || die '缺少 setsid（util-linux）'
# Its warnings (no swap limit and the like) only when it fails.
problem=$(docker info 2>&1 >/dev/null) ||
    die "当前用户无法访问 Docker daemon（rebuild.sh 在 Docker 宿主机上运行）：$problem"

# A swap ends every session in the container, and a terminal that reaches the host through it with them: its
# hangup would put the old container back, every time.
if [[ -z $check_only && -n $on_terminal && -z ${TMUX:-} && -z ${STY:-} ]]; then
    client=${SSH_CONNECTION:-}
    client=${client%% *}
    # sudo drops SSH_CONNECTION; the terminal's login record still names where it came from.
    [[ -n $client ]] || client=$(who -m 2>/dev/null | sed -n 's/.*(\([0-9.]*\))$/\1/p') || client=
    addresses=$(docker container inspect -- "$name" 2>/dev/null | tool addresses - 2>/dev/null) || addresses=
    if [[ -n $client ]] && grep -qxF -- "$client" <<< "$addresses"; then
        die '这个终端经容器连到宿主机，替换时会随容器断开，脚本因此会换回原来的容器。请在宿主机上用 tmux 运行（tmux new -s rebuild）'
    fi
    if [[ -n ${SUDO_USER:-} ]]; then
        say '提示：经 sudo 运行，看不出是否在 tmux 或 screen 里（sudo 去掉了它们的环境变量）。不在的话，替换时终端若断开，脚本会换回原来的容器；建议在 tmux 里运行'
    else
        say '提示：不在 tmux 或 screen 里。替换时终端若断开，脚本会换回原来的容器；建议在 tmux 里运行'
    fi
fi

# The record of a swap cut off by kill -9 or a power cut around the old container's rename: that of a container that
# stood aside where it bears the name the record has; else none stood aside (yet: the new container it names may be
# kept still), and the record is dropped.
for record in "$backups/$name-"*.retiring; do
    [[ -e $record ]] || continue
    retired_id= to=
    { { read -r retired_id _; read -r to; } < "$record"; } 2>/dev/null || true
    aside_state=$(docker container inspect -- "$(basename -- "${record%.retiring}")" 2>/dev/null | tool state - 2>/dev/null) ||
        aside_state=
    if [[ -n $retired_id && $aside_state == "$retired_id "* ]]; then
        mv -f -- "$record" "${record%.retiring}.retired" 2>/dev/null || true
    elif [[ -z $to || $(docker container inspect -- "$box" 2>/dev/null | tool field - Id 2>/dev/null) != "$to" ]]; then
        rm -f -- "$record"          # kept while its new container is there: keeping that one names the old one so
    fi
done

# A new container that a run cut off by kill -9 or a power cut left behind.
if docker container inspect -- "$box" > "$stage/box.json" 2>/dev/null; then
    read -r _ _ box_running _ <<< "$(tool state "$stage/box.json")"
    if [[ $box_running == true ]]; then
        box_image=$(tool field "$stage/box.json" Image)
        if docker container inspect -- "$name" > "$stage/held.json" 2>/dev/null; then
            read -r held_id _ _ held_policy <<< "$(tool state "$stage/held.json")"
            # The name the record of the cut-off run gives it, which its listing bears too.
            keep_as=$old
            for record in "$backups/$name-"*.retiring; do
                retired_id= to=
                { { read -r retired_id _; read -r to; } < "$record"; } 2>/dev/null || continue
                [[ $retired_id != "$held_id" || $to != "$(tool field "$stage/box.json" Id)" ]] ||
                    keep_as=$(basename -- "${record%.retiring}")
            done
            keep=$held_policy policy_hint=
            [[ $keep != no ]] || keep=always
            [[ $held_policy == always ]] ||
                policy_hint="（$name 的重启策略现在是 $held_policy，原来是 always 的话再执行 docker update --restart=always $name）"
            die "上次重建被打断，留下的 $box 在运行，占着端口，可能已经替 $name 服务过：删掉它，它在家目录以外的改动就没了（上次运行的日志和改动清单在 $backups）。先 docker exec $box docker-tun-status 看看。保留它：docker update --restart=no $name && docker rename $name $keep_as && docker rename $box $name && docker update --restart=$keep $name && docker tag ${box_image#sha256:} $repo:checked；不要它就执行：docker rm -f $box && docker start $name$policy_hint"
        fi
        former=$(stood_aside "$(tool field "$stage/box.json" Id)")
        if [[ -n $former ]]; then
            drop="docker rm -f $box && docker rename $former $name && docker update --restart=always $name && docker start $name"
        else
            drop="docker rm -f $box，再把停着的原容器（docker ps -a --filter name=$name 里最近的 $name-时间）改名为 $name、docker update --restart=always $name 并启动"
        fi
        die "上次重建被打断，留下的 $box 在运行，占着端口，$name 不存在：$box 可能已经替 $name 服务过，删掉它，它在家目录以外的改动就没了（上次运行的日志和改动清单在 $backups）。先 docker exec $box docker-tun-status 看看。保留它：docker rename $box $name && docker update --restart=always $name && docker tag ${box_image#sha256:} $repo:checked；不要它：$drop"
    fi
    box_from=$(tool field "$stage/box.json" Config Image)
    [[ $box_from == "$repo:candidate" || $box_from == "$repo:rebuild-check-"* ]] ||
        die "已经有名为 $box 的容器，不是重建留下的（它的镜像是 $box_from）。请先给它改个名：docker rename $box 其他名字"
    box_started=$(tool field "$stage/box.json" State StartedAt)
    if [[ $box_started != 0001-01-01T00:00:00Z ]]; then
        held_note=
        if docker container inspect -- "$name" > "$stage/held.json" 2>/dev/null; then
            read -r _ _ held_running held_policy <<< "$(tool state "$stage/held.json")"
            [[ $held_running == true ]] || held_note+="；$name 现在停着，用它就执行 docker start $name"
            [[ $held_policy == always ]] ||
                held_note+="；$name 的重启策略现在是 $held_policy，原来是 always 的话执行 docker update --restart=always $name"
        elif former=$(stood_aside "$(tool field "$stage/box.json" Id)") && [[ -n $former ]]; then
            held_note="；$name 不存在，用原来的容器就执行 docker rename $former $name && docker update --restart=always $name && docker start $name"
        else
            held_note="；$name 不存在，用原来的容器就把它（docker ps -a --filter name=$name 里最近的 $name-时间）改名为 $name、docker update --restart=always $name 并启动"
        fi
        die "上次重建留下的 $box 停着，但运行过（$box_started 启动），可能替 $name 服务过。看过之后不要它：docker rm $box；要留着就改个名：docker rename $box 其他名字$held_note"
    fi
    docker rm "$box" >/dev/null || die "删不掉上次重建留下的 $box：docker rm $box"
    say "删除了上次重建留下的 $box（停着，从没启动过）"
fi
# What a run that kill -9 or a power cut stopped left besides: a container a flattening exports, and image tags of
# its own. Nothing else runs now (the lock), and nothing else is named so. And the containers earlier rebuilds
# kept, which stand stopped with policy no: one that Docker would start as well races $name for its ports.
while read -r other; do
    rest=${other#"$name-"}
    if [[ $rest != "$other" && $rest =~ ^flat-[0-9]{8}T[0-9]{6}Z$ ]]; then
        docker rm -f "$other" >/dev/null && say "删除了以前的重建被打断时留下的容器 $other"
    elif [[ $rest != "$other" && $rest =~ ^(failed-)?[0-9]{8}T[0-9]{6}Z$ ]] &&
            docker container inspect -- "$other" > "$stage/other.json" 2>/dev/null; then
        read -r _ _ other_running other_policy <<< "$(tool state "$stage/other.json")"
        [[ $other_running != true ]] || running_kept+=("$other")
        [[ $other_policy == no ]] ||
            say "注意：以前重建留下的 $other 重启策略是 $other_policy，Docker 服务或宿主重启时它$([[ $other_policy == always ]] && printf 会 || printf 可能)和 $name 一起启动、争用端口：docker update --restart=no $other"
        # Stopped, but started after it stood aside (later than the time in its name): what it changed then, $name
        # lacks. Not one that failed its acceptance, which never had the name, nor the one this run brings back.
        if [[ $other_running != true && $rest != failed-* && $other != "$rollback" ]]; then
            other_ran=$(tool started "$stage/other.json" 2>/dev/null) || other_ran=
            ran_digits=${other_ran#* }
            ran_digits=${ran_digits//[^0-9]/}
            if [[ $ran_digits =~ ^[0-9]{14}$ ]] && (( 10#$ran_digits > 10#${rest//[^0-9]/} )); then
                say "注意：以前重建留下的 $other 退下之后又运行过（最近一次在 ${other_ran#* } 启动：换回在验收时被打断或没有通过，或者有人启动过它），那时它在家目录以外的改动只在它里面，$name 里没有。要用它：$(rollback_command "$other")"
            fi
        fi
    fi
done < <(docker ps -a --format '{{.Names}}')
while read -r leftover; do
    [[ $leftover == "$repo:rebuild-"* && ${leftover#"$repo:rebuild-"} =~ ^(base|flat|check)-[0-9]{8}T[0-9]{6}Z$ ]] ||
        continue
    docker image rm "$leftover" >/dev/null && say "删除了以前的重建被打断时留下的镜像标签 $leftover"
done < <(docker image ls --format '{{.Repository}}:{{.Tag}}' -- "$repo")
! docker container inspect -- "$old" >/dev/null 2>&1 || die "已经有名为 $old 的容器，过一秒再运行"

if [[ -n $rollback ]]; then
    if ! docker container inspect -- "$rollback" > "$stage/back.json" 2>/dev/null; then
        # A rollback cut off after the kept container took the name: its record, under its former name, has the ID of
        # the container that holds the name; still .retired, that one did not finish. This run does what that one did
        # not, in steps not interrupted.
        retired_id=
        for record in "$backups/$rollback.retired" "$backups/$rollback.returned"; do
            { read -r retired_id _ < "$record"; } 2>/dev/null && break
            retired_id=
        done
        held=
        [[ -z $retired_id ]] || held=$(docker container inspect -- "$name" 2>/dev/null | tool state - 2>/dev/null) || held=
        [[ -n $retired_id && $held == "$retired_id "* ]] ||
            die "没有容器 $rollback。上次换回若在交接时被打断，它可能已经改名为 $name：用 docker ps -a --filter name=$name 核对"
        docker container inspect -- "$name" > "$stage/back.json" || die "读不出容器 $name"
        read -r back_id _ back_running back_policy <<< "$(tool state "$stage/back.json")"
        back_image=$(tool field "$stage/back.json" Image)
        back_name=$rollback             # as a step that fails says it
        cut_short=
        [[ ! -e $backups/$rollback.retired ]] || cut_short=1
        # Stopped, it needs the ports, which a kept container that runs holds.
        [[ $back_running == true ]] || kept_in_the_way "$rollback"
        former=$(stood_aside "$back_id" "${rollback#"$name-"}")
        trap '' HUP INT QUIT PIPE TERM TSTP
        docker() { setsid -w docker "$@"; }
        policy=$back_policy
        [[ $policy != no ]] || policy=always
        did=
        if [[ $back_policy != "$policy" ]]; then
            docker update --restart="$policy" "$back_id" >/dev/null || lone_left
            did+="把重启策略设为 $policy、"
        fi
        if [[ $back_running != true ]]; then
            docker start "$back_id" >/dev/null || lone_left
            did+="启动了它、"
        fi
        if ! healthy "$back_id"; then
            [[ -z $former ]] || aside_note "$former"
            not_healthy "$back_id" "$name（原 $rollback）" "$back_image"
        fi
        checked_image=$(docker image inspect -- "$repo:checked" 2>/dev/null | tool field - Id 2>/dev/null) || checked_image=
        checked_note="；$repo:checked 指向它的镜像"
        if docker tag "$back_image" "$repo:checked"; then
            [[ $checked_image == "$back_image" ]] || did+="把 :checked 改指它的镜像、"
        else
            say "注意：没能把 :checked 指回它的镜像：docker tag ${back_image#sha256:} $repo:checked"
            checked_note="；:checked 没有改指，见上面的命令"
        fi
        mv -f -- "$backups/$rollback.retired" "$backups/$rollback.returned" 2>/dev/null || true
        if [[ -n $cut_short ]]; then
            printf '补完了上次没有完成的换回：%s 现在是 %s（容器 %s），通过 docker-tun-status，重启策略 %s%s。\n' \
                "$name" "$rollback" "${back_id:0:12}" "$policy" "$checked_note"
        else
            printf '换回 %s 早已完成：%s 就是它（容器 %s），通过 docker-tun-status，重启策略 %s%s。%s\n' \
                "$rollback" "$name" "${back_id:0:12}" "$policy" "$checked_note" "${did:+这次${did%、}。}"
        fi
        set_aside
        exit 0
    fi
    read -r back_id back_name back_running back_policy <<< "$(tool state "$stage/back.json")"
    back_image=$(tool field "$stage/back.json" Image)
    suffix=${back_name#"$name-"}
    [[ $suffix != "$back_name" && $suffix =~ ^[0-9]{8}T[0-9]{6}Z$ ]] ||
        die "$rollback 不是重建时留下的容器（名字应为 $name-时间，见重建结束时打印的换回命令）"
    label=$back_name
    swapped=
    if docker container inspect -- "$name" > "$stage/old.json" 2>/dev/null; then
        read -r from_id _ from_running policy <<< "$(tool state "$stage/old.json")"
    else
        from_id= from_running=
    fi
    # One that runs holds the ports that the kept container needs; with $name running there is none.
    [[ $from_running == true ]] || kept_in_the_way "$back_name"
    if [[ -n $from_id ]]; then
        policy_note "$policy"
        # Not one to start with Docker while it is on trial: cut off, the two would race for the ports.
        if [[ $back_policy != no ]]; then
            docker update --restart=no "$back_id" >/dev/null || die "没能把 $back_name 的重启策略改为 no：docker update --restart=no $back_name"
            say "$back_name 的重启策略原是 $back_policy，改为 no：接过名字时才得到 $name 的策略 $policy"
        fi
        # Since when the current container has held the name: when the kept one stood aside for it, as the swap
        # recorded. Without the record, Docker's stop time, unless the kept one has run since it stood aside
        # (started later than the time in its name): then it says nothing of when.
        # Whether the kept container ran after it stood aside: started later than the time in its name.
        back_ran=$(tool started "$stage/back.json" 2>/dev/null) || back_ran=
        ran_digits=${back_ran#* }
        ran_digits=${ran_digits//[^0-9]/}
        [[ $ran_digits =~ ^[0-9]{14}$ ]] && (( 10#$ran_digits > 10#${suffix//[^0-9]/} )) || back_ran=
        # since_what names the containers as they are now; since_said, for the end and that rollback run again, as
        # they are then: the one brought back is $name, the current one is set aside.
        since= since_text= since_what= since_said= restarted= retired_id= listed_since=
        { read -r retired_id since since_text < "$backups/$back_name.retired"; } 2>/dev/null || true
        if [[ $retired_id == "$back_id" && $since =~ ^[0-9]+$ && -n $since_text ]]; then
            since_what="$back_name 退下时记下的时刻" since_said="$name 先前退下时记下的时刻"
        else
            since= since_text=
            if [[ -n $back_ran ]]; then
                restarted=${back_ran#* }        # Docker's stop time moved with that run: it says nothing of when
            else
                read -r since since_text <<< "$(tool finished "$stage/back.json")" || true
                since_what="$back_name 最后停下的时刻" since_said="$name 换上之前最后停下的时刻"
            fi
        fi
        # The current container took the name from it before (it came back since, or the current one was made from
        # it): what that one changed since then, it lacks, though a listing when it came back may have missed some
        # (that container was stopped then, or that run cut off).
        earlier=$(handed_over "$back_id" "$from_id")
        if [[ -n $earlier ]] && [[ -z $since || ${earlier%% *} -lt $since ]]; then
            read -r since since_text <<< "$earlier"
            since_what="现在的 $name 当初从 $back_name 接过名字的时刻" since_said="换下的容器当初从 $name 接过名字的时刻"
            restarted=
        fi
        # It took the name from the current container before (that one came back since): what the current one changed
        # since then, it lacks.
        earlier=$(handed_over "$from_id" "$back_id")
        if [[ -n $earlier ]] && [[ -z $since || ${earlier%% *} -lt $since ]]; then
            read -r since since_text <<< "$earlier"
            since_what="$back_name 当初从现在的 $name 接过名字的时刻" since_said="$name 当初从换下的容器接过名字的时刻"
            restarted=
        fi
        # The current container ran after it stood aside itself, then took the name from it, maybe more than once:
        # what the current one changed since it first stood aside so, it lacks, as their records say. Not what another
        # container changed since then.
        earlier=$(handed_over "$back_id" "$from_id" ran)
        if [[ -n $earlier ]] && [[ -z $since || ${earlier%% *} -lt $since ]]; then
            read -r since since_text <<< "$earlier"
            since_what="现在的 $name 先前退下的时刻，它退下之后运行过" since_said="换下的容器先前退下的时刻，它退下之后运行过"
            restarted=
        fi
        # It ran after it stood aside, maybe more than once (Docker keeps the last start only): what it changed since
        # it stood aside, the current container lacks. The record of that one says so, for a rollback from this one.
        [[ -z $back_ran ]] || to_ran=$(aside_of "$back_name" "$back_id") || to_ran=
        # Files unpacked from an image made later have ctimes of then: such a listing would hold them all.
        made=$(docker image inspect -- "$(tool field "$stage/old.json" Image)" 2>/dev/null | tool created - 2>/dev/null) ||
            made=
        remade=
        if [[ $from_running == true && -n $since && -n $made ]] && (( ${made%% *} > since )); then
            remade=${made#* }
        elif [[ $from_running == true && -n $since ]]; then
            printf '列出现在的 %s 自 %s（%s）起在家目录以外改过的文件…\n' "$name" "$since_text" "$since_what"
            list_changes "$from_id" "$since"
            [[ $listing != complete ]] || listed_since=$since
            keep_changes
        fi
        window="${since:--} unlisted"
        [[ -z $listed_since || ( -s $stage/changed && -z $kept_list ) ]] || window="$since listed"
        said=$(changes_said) || true
        to_id=$back_id to_name=$back_name to_running=$back_running
        printf '换回 %s：停下现在的 %s（容器里的会话会断开），%s 通过 docker-tun-status 才接过名字和重启策略…\n' \
            "$back_name" "$name" "$back_name"
        swap
        swapped=1
    else
        # Nothing holds the name: the container left by the rebuild takes it, in a few steps not interrupted. So does
        # a rollback cut off between the renames, run again: the container it set aside is named by its record, first
        # where this fails, as then none may serve.
        former=$(stood_aside "$back_id" "$suffix")
        trap '' HUP INT QUIT PIPE TERM TSTP
        docker() { setsid -w docker "$@"; }
        policy=always
        docker rename "$back_id" "$name" && docker update --restart="$policy" "$back_id" >/dev/null &&
            docker start "$back_id" >/dev/null || lone_left
        if ! healthy "$back_id"; then
            [[ -z $former ]] || aside_note "$former"
            not_healthy "$back_id" "$name（原 $back_name）" "$back_image"
        fi
    fi
    checked_note="；$repo:checked 指向它的镜像"
    docker tag "$back_image" "$repo:checked" || {
        say "注意：没能把 :checked 指回它的镜像：docker tag ${back_image#sha256:} $repo:checked"
        checked_note="；:checked 没有改指，见上面的命令"
    }
    # The record has served. Kept as .returned: should this container step aside again, what was listed when it stood
    # aside before can be named; and the same rollback run again finds the container by it.
    mv -f -- "$backups/$back_name.retired" "$backups/$back_name.returned" 2>/dev/null || true
    printf '%s 现在是 %s（容器 %s），通过 docker-tun-status，重启策略 %s%s。\n' \
        "$name" "$back_name" "${back_id:0:12}" "$policy" "$checked_note"
    if [[ -n $swapped ]]; then
        printf '换下的容器停着保留：%s。再换回去：%s\n' "$old" "$(rollback_command "$old")"
        printf '%s\n' "$said"
    else
        set_aside
    fi
    exit 0
fi

if ! docker container inspect --size -- "$name" > "$stage/old.json" 2>/dev/null; then
    kept_note 不存在
    latest=$(stood_aside "")
    [[ -z $latest ]] ||
        die "容器 $name 不存在。最近换下的是 $latest，要用它：$(rollback_command "$latest")（名字下没有容器，它直接接过名字）。上次换回若在交接时被打断，也可以重跑那次的命令"
    die "容器 $name 不存在。若是上次重建或换回被 kill -9 或断电打断，用 docker ps -a --filter name=$name 查看"
fi
facts=$(tool facts "$stage/old.json") || exit 1
read -r old_id running policy size_rw size_rootfs <<< "$facts"
[[ $running == true ]] || kept_note 没有运行
# Stopped with policy no, made by a rebuild or docwork.sh, and :checked not at its image: a handover cut off after
# this container took the name and before its policy and the tag, the last steps. One whose image :checked names
# finished its handover, or has policy no by choice.
if [[ $running != true && $policy == no ]]; then
    held_from=$(tool field "$stage/old.json" Config Image)
    held_image=$(tool field "$stage/old.json" Image)
    checked_image=$(docker image inspect -- "$repo:checked" 2>/dev/null | tool field - Id 2>/dev/null) || checked_image=
    if [[ ($held_from == "$repo:candidate" || $held_from == "$repo:checked") && -n $checked_image &&
            $held_image != "$checked_image" ]]; then
        die "容器 $name 没有运行，重启策略是 no，$repo:checked 也没有指向它的镜像：多半是上次重建或换回在它接过名字之后、设上重启策略之前被打断（上次运行的日志和改动清单在 $backups）。刚启动时 docker-tun-status 可能要过一会儿才通过。补完交接：docker update --restart=always $name && docker start $name && docker exec $name docker-tun-status && docker tag ${held_image#sha256:} $repo:checked"
    fi
fi
[[ $running == true ]] ||
    die "容器 $name 没有运行，先 docker start $name 再重建（若说端口已被占用，用 docker ps 看是哪个容器占着）"
(( size_rw >= 0 && size_rootfs >= 0 )) || die "读不出容器 $name 的大小"
policy_note "$policy"
tool flags "$stage/old.json" > "$stage/flags"
tool cmd "$stage/old.json" > "$stage/cmd"
[[ -z $flatten ]] || tool changes "$stage/old.json" > "$stage/changes"

printf '检查现有容器…\n'
docker exec "$old_id" docker-tun-status || die "现有容器没有通过 docker-tun-status，请先修复再重建"
docker exec "$old_id" python3 -I -c "$xattr_script" / > "$stage/xattrs" || die '读不出现有容器里文件的扩展属性'
# An ACL may be how colleagues reach a directory, and would be gone without a word. Those that systemd-tmpfiles
# gives the journal (the a+ lines of tmpfiles.d/systemd.conf, applied by every upgrade of systemd) are only named:
# no journald runs here to need them, and the next upgrade puts them back.
journal='^"/(var/log|run/log)/journal[/"]'                # a path as xattr_script quotes it
awk -v journal="$journal" '$1 == "acl" && $2 !~ journal' "$stage/xattrs" > "$stage/acls"
if [[ -s $stage/acls ]]; then
    say "家目录以外有 $(wc -l < "$stage/acls") 个文件或目录带 ACL，docker commit 带不过去，新容器里会只剩普通权限："
    awk 'NR <= 20 { sub(/^acl /, ""); print }' "$stage/acls" >&2
    die '没有重建。这些 ACL 可能是给同事开的权限。在容器里：sudo apt-get install acl；sudo getfacl -p -R 路径… > ~/acl-backup.txt 记下（家目录不随容器替换）；sudo setfacl -b -R 路径… 去掉；重建之后 sudo setfacl --restore=$HOME/acl-backup.txt 加回。以后每次重建之前都要这样去掉'
fi
if [[ -s $stage/xattrs ]]; then
    printf '注意：家目录以外有 %s 个文件或目录带扩展属性，新镜像里不会有（docker commit 只带 security.capability）%s：\n' \
        "$(wc -l < "$stage/xattrs")" "$( (( $(wc -l < "$stage/xattrs") <= 20 )) || printf '，只列前 20 个')"
    awk 'NR <= 20 { sub(/^[a-z]+ /, ""); print }' "$stage/xattrs"
    ! awk -v journal="$journal" '$1 == "acl" && $2 ~ journal { found = 1 } END { exit !found }' "$stage/xattrs" ||
        printf '其中 journal 目录的 ACL 是 systemd 升级时 systemd-tmpfiles 加的，容器里不跑 journald，用不上；下次升级 systemd 会再加上。\n'
fi
mkdir -p -- "$stage/build/bin"
cp -- "$src"/{Dockerfile,.dockerignore,entrypoint.sh,status.py,config.py,policy.py} "$stage/build/"
if [[ -n $core ]]; then
    cp -- "$core" "$stage/build/bin/sing-box"
    docker exec "$old_id" sha256sum /usr/local/bin/sing-box > "$stage/old.core" || die '读不到容器里的 sing-box'
    printf '核心换成 %s（sha256 %s），容器里现在的是 %s\n' "$core" \
        "$(sha256sum < "$core" | cut -c1-12)" "$(cut -c1-12 "$stage/old.core")"
else
    docker cp "$old_id:/usr/local/bin/sing-box" "$stage/build/bin/sing-box" >/dev/null || die '读不到容器里的 sing-box'
fi
docker cp "$old_id:/etc/sing-box/docker-tun.json" "$stage/build/sing-box.json" >/dev/null ||
    die '读不到容器里的 /etc/sing-box/docker-tun.json'
python3 -I "$stage/build/config.py" "$stage/build/sing-box.json" >/dev/null ||
    die '本目录的 config.py 不接受容器里的 sing-box 配置'
# What the new image changes: this directory's files where they differ from the container's, else nothing.
python3 -I "$stage/build/status.py" --fingerprint > "$stage/want.fingerprint"
if docker exec "$old_id" docker-tun-status --fingerprint > "$stage/old.fingerprint" 2>/dev/null; then
    if cmp -s -- "$stage/want.fingerprint" "$stage/old.fingerprint"; then
        printf '部署文件与容器里的相同：新镜像固化的就是容器现在运行的文件。\n'
    else
        printf '与容器里的部署文件相比：\n'
        while read -r hash file; do
            if grep -qxF -- "$hash $file" "$stage/old.fingerprint"; then
                printf '相同  %s\n' "$file"
            else
                printf '不同  %s\n' "$file"
            fi
        done < "$stage/want.fingerprint"
    fi
fi
facts_of docker exec "$old_id" /bin/sh -c "$facts_script" > "$stage/old.facts" ||
    die '读不出现有容器的 SSH 主机密钥和账号'

# A commit copies the write layer, a flattening the whole filesystem once more; 2 GiB to spare besides.
root_dir=$(docker info -f '{{.DockerRootDir}}')
free=$(df -Pk -- "$root_dir" | awk 'NR == 2 {print $4}') || die "读不出 $root_dir 的剩余空间"
need=$(( (size_rw + (flatten ? size_rootfs : 0)) / 1024 + 2 * 1024 * 1024 ))
(( free >= need )) || die "$root_dir 只剩 $((free / 1024)) MiB，重建约需 $((need / 1024)) MiB"

# A commit adds a layer and the Dockerfile six. Docker registers no layer on a parent 125 deep: on an image of 125
# layers not even a commit works, --flatten's neither. So a rebuild leaves at most 124.
layers=$(docker image inspect -- "$(tool field "$stage/old.json" Image)" | tool layers -) ||
    die '读不出现有容器镜像的层数'
(( layers < 125 )) ||
    die "现有容器的镜像已有 $layers 层，到了 Docker 的上限 125，连快照都拍不了，rebuild.sh 做不了。手工做法见 README「重建镜像」第 1 步"
if [[ -z $flatten ]] && (( layers + 7 > 124 )); then
    die "现有容器的镜像已有 $layers 层，重建再加 7 层会超过 124（Docker 的上限是 125，到了上限连 --flatten 也做不了）。请加 --flatten 重建"
fi

epoch=$(date +%s)
snapshot=$(date -u '+%Y-%m-%d %H:%M:%S UTC')
printf '给容器拍快照（写层约 %s MiB）。docker commit 期间容器暂停，里面的会话卡住，快照完成后继续；这时按 Ctrl-C 也要等快照做完才停…\n' \
    "$((size_rw / 1048576))"
base=$repo:rebuild-base-$stamp
scratch+=("$base")
setsid -w docker commit "$old_id" "$base" >/dev/null      # completed by Docker anyway: then removed by finish
if [[ -n $flatten ]]; then
    printf '压成单层并清理 /tmp 和 apt 缓存…\n'
    flat_box=$name-flat-$stamp
    docker run --name "$flat_box" --network none --no-healthcheck --entrypoint /bin/sh "$base" \
        -ec 'find /tmp -mindepth 1 -delete; apt-get clean' >/dev/null
    mapfile -d '' -t import_changes < "$stage/changes"
    scratch+=("$repo:rebuild-flat-$stamp")
    docker export "$flat_box" | setsid -w docker import "${import_changes[@]}" - "$repo:rebuild-flat-$stamp" >/dev/null
    docker rm "$flat_box" >/dev/null
    flat_box=
    base=$repo:rebuild-flat-$stamp
fi

printf '构建新镜像…\n'
if [[ -n $check_only ]]; then
    build_tag=$repo:rebuild-check-$stamp            # --check leaves :candidate and :checked where they are
    scratch+=("$build_tag")
else
    build_tag=$repo:candidate
fi
docker build --build-arg "BASE_IMAGE=$base" --iidfile "$stage/image.id" -t "$build_tag" "$stage/build"
image=$(<"$stage/image.id")

# The new image holds these files and nothing else of the scheme, and kept what the container must keep.
docker run --rm --network none --no-healthcheck --entrypoint /usr/local/bin/docker-tun-status "$image" \
    --fingerprint > "$stage/new.fingerprint"
diff -- "$stage/want.fingerprint" "$stage/new.fingerprint" >&2 || die '新镜像里的部署文件与本目录不同'
facts_of docker run --rm --network none --no-healthcheck --entrypoint /bin/sh "$image" -c "$facts_script" \
    > "$stage/new.facts" || die '读不出新镜像的 SSH 主机密钥和账号'
docker run --rm --network none --no-healthcheck --entrypoint /usr/bin/sha256sum "$image" /usr/local/bin/sing-box \
    > "$stage/new.core"
[[ $(cut -c1-64 "$stage/new.core") == "$(sha256sum < "$stage/build/bin/sing-box" | cut -c1-64)" ]] ||
    die "新镜像里的 sing-box 不是${core:-容器里的那个}"
if ! diff -- "$stage/old.facts" "$stage/new.facts" >/dev/null; then
    say '新镜像与现有容器不同（key 是 SSH 主机公钥，其余是相应文件的摘要）：'
    diff -- "$stage/old.facts" "$stage/new.facts" >&2
    die '没有替换。若是快照之后有人改了账号、sudo、sshd 配置、计划任务、软件包、代理配置或核心，再运行一次即可'
fi

printf '在隔离容器里测试新镜像（约一分钟）…\n'
bash "$src/tests/docker-cycle.sh" "$image" 9<&- || die '隔离测试没有通过，现有容器没有改动'

# The new container is made, and its settings compared with the old one's, before anything of the old one
# changes; under --check too. Creating it binds no port, so it can sit next to the running one.
mapfile -d '' -t create_flags < "$stage/flags"
mapfile -d '' -t create_args < "$stage/cmd"
creating=1
new_id=$(docker create --name "$box" --restart no "${create_flags[@]}" "$build_tag" "${create_args[@]}")
docker container inspect -- "$new_id" > "$stage/new.json"
tool compare "$stage/old.json" "$stage/new.json" "$image"
if [[ -n $check_only ]]; then
    printf '检查通过：新镜像 %s 通过了隔离测试，按它新建的容器与现有容器设置相同；现有容器和镜像标签没有改动。\n' \
        "${image:7:12}"
    exit 0
fi

printf '列出快照之后旧容器在家目录以外改过的文件…\n'
list_changes "$old_id" "$epoch"
keep_changes
window="$epoch unlisted"
[[ $listing != complete || ( -s $stage/changed && -z $kept_list ) ]] || window="$epoch listed"
# Read again last before the swap: what changed since the snapshot would stay behind in the old container.
facts_of docker exec "$old_id" /bin/sh -c "$facts_script" > "$stage/old.facts" ||
    die '读不出现有容器的 SSH 主机密钥和账号'
if ! diff -- "$stage/old.facts" "$stage/new.facts" >&2; then
    die "快照（$snapshot）之后容器里的账号、sudo、sshd 配置、计划任务、软件包、代理配置或核心有改动，没有替换。再运行一次即可"
fi

printf '替换：停下 %s（容器里的会话会断开），启动新容器；新容器通过 docker-tun-status 后接过名字和重启策略，旧容器改名为 %s…\n' \
    "$name" "$old"
from_id=$old_id from_running=true to_id=$new_id to_name= label=新容器
swap
checked_note="（$repo:checked）"
docker tag "$image" "$repo:checked" || {
    say "注意：没能给新镜像打上 :checked 标签：docker tag ${image#sha256:} $repo:checked"
    checked_note="（:checked 没有改指，见上面的命令）"
}
printf '替换完成：%s 换成了新镜像 %s%s，通过 docker-tun-status。旧容器停着保留：%s。\n' \
    "$name" "${image:7:12}" "$checked_note" "$old"
report_changes "快照（$snapshot）之后旧容器" 新容器
host_name=$(tool field "$stage/old.json" Config Hostname)
[[ $host_name != "${old_id:0:12}" ]] ||
    printf '新容器的主机名仍是 %s（旧容器 ID 的前 12 位）。在宿主机上请用名字 %s 指代它，docker 命令里写 %s 会指到停着的旧容器。\n' \
        "$host_name" "$name" "$host_name"
(( (flatten ? 7 : layers + 7) + 7 <= 124 )) ||
    printf '提示：新镜像有 %s 层，下次重建请加 --flatten（不加会超过 124 层）。\n' "$((flatten ? 7 : layers + 7))"
printf '约一分钟后 docker ps 应显示 healthy；也可以 docker exec %s docker-tun-status --udp 再核对一遍。\n' "$name"
printf '确认不再需要旧容器后：docker rm %s，再用 docker image prune 清理不再有标签的旧镜像（docker container prune 和 docker system prune 也会删掉停着的旧容器）。\n' \
    "$old"
printf '换回旧容器：%s\n' "$(rollback_command "$old")"
exit 0
