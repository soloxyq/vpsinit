#!/bin/bash
# Run on the Docker host against an image built from this revision. With SOURCE_DIR, the files in it
# replace the installed ones, so a revision can be tested on the image of a running container.
set -euo pipefail
if (( $# < 1 || $# > 2 )); then
    echo "Usage: bash $0 LOCAL_IMAGE_TAG [SOURCE_DIR]" >&2
    exit 2
fi
mounts=()
if (( $# == 2 )); then
    src=$(cd -- "$2" && pwd)
    for name in entrypoint.sh status.py config.py policy.py docker-tun.json; do
        [[ $name == docker-tun.json && ! -e $src/$name ]] ||
            mounts+=(--mount "type=bind,src=$src/$name,dst=/run/source/$name,readonly")
    done
fi

# This container owns a fresh bridge namespace. No shared namespace, volume or published port.
docker run --rm -i --pull=never --network bridge --init --restart=no --no-healthcheck \
    --device=/dev/net/tun --cap-add=NET_ADMIN --dns 8.8.8.8 \
    --sysctl net.ipv6.conf.all.disable_ipv6=1 --sysctl net.ipv6.conf.default.disable_ipv6=1 \
    "${mounts[@]}" --entrypoint /usr/bin/python3 "$1" -I -u - <<'PY'
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import time

ENTRY = ['/bin/bash', '/usr/local/sbin/docker-tun-entrypoint']
STATUS = ['/usr/bin/python3', '-I', '/usr/local/bin/docker-tun-status', '--local']
CORE = Path('/usr/local/bin/sing-box')
CONFIG = Path('/etc/sing-box/docker-tun.json')
UNREACHABLE = {errno.ENETUNREACH, errno.EHOSTUNREACH}
NOBODY = 65534
# Copies, so that root owns them as it does in an image. One of the first revision (919b9d9) lacks some of them.
for name, target, mode in (('entrypoint.sh', '/usr/local/sbin/docker-tun-entrypoint', 0o755),
                           ('status.py', '/usr/local/bin/docker-tun-status', 0o755),
                           ('config.py', '/usr/local/lib/docker-tun/config.py', 0o644),
                           ('policy.py', '/usr/local/lib/docker-tun/policy.py', 0o644),
                           ('docker-tun.json', CONFIG, 0o644)):
    source, target = Path('/run/source', name), Path(target)
    if source.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.unlink(missing_ok=True)
        shutil.copyfile(source, target)
        target.chmod(mode)
fields = subprocess.check_output(
    ['/usr/bin/python3', '-I', '/usr/local/lib/docker-tun/config.py', str(CONFIG)], text=True).split()
tun, _, upstream, _ = fields
public = '203.0.113.7' if upstream != '203.0.113.7' else '203.0.113.8'
lan = '10.0.0.1'


def ip(*args):
    subprocess.run(['ip', '-4', *args], check=True)


def ip_json(*args):
    return json.loads(subprocess.check_output(['ip', '-j', '-N', '-4', *args], text=True))


def route_device(destination):
    result = subprocess.run(['ip', '-j', '-4', 'route', 'get', destination], capture_output=True, text=True)
    return json.loads(result.stdout)[0]['dev'] if result.returncode == 0 else None


def status():
    return subprocess.run(STATUS, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode


def until(condition, seconds, what, controller=None):
    deadline = time.monotonic() + seconds
    while not condition():
        if controller is not None and controller.poll() is not None:
            raise RuntimeError(f'entrypoint exited with {controller.returncode} while waiting for {what}')
        if time.monotonic() > deadline:
            raise RuntimeError(f'timed out waiting for {what}')
        time.sleep(0.1)


def banner():
    try:
        with socket.create_connection(('127.0.0.1', 22), timeout=1) as peer, peer.makefile('rb') as reader:
            return reader.readline(256).startswith(b'SSH-')
    except OSError:
        return False


def connect_errno(kind):
    """What connecting to the public address says, for a socket of this process's user."""
    with socket.socket(socket.AF_INET, kind) as peer:
        peer.settimeout(1)
        return peer.connect_ex((public, 443))


def blocked():
    errors = [connect_errno(socket.SOCK_STREAM), connect_errno(socket.SOCK_DGRAM)]
    os.seteuid(NOBODY)
    try:
        errors += [connect_errno(socket.SOCK_STREAM), connect_errno(socket.SOCK_DGRAM)]
    finally:
        os.seteuid(0)
    return all(code in UNREACHABLE for code in errors) and route_device(public) is None


def forwarding():
    return (route_device(public) == tun and route_device(upstream) == uplink and route_device(lan) == lan_dev)


def core_pid():
    pids = []
    for exe in Path('/proc').glob('[0-9]*/exe'):
        try:
            if os.readlink(exe) == str(CORE):
                pids.append(int(exe.parent.name))
        except (FileNotFoundError, PermissionError):
            continue
    assert len(pids) == 1, pids
    return pids[0]


def start():
    controller = subprocess.Popen(ENTRY)
    until(lambda: banner() and forwarding(), 30, 'SSH and the TUN route', controller)
    return controller


def stop(controller):
    controller.terminate()
    controller.wait(timeout=20)
    assert not Path('/sys/class/net', tun).exists() and blocked() and not banner()


def fail_core(controller):
    """Kill the core while the supervisor is stopped, so that the outage can be looked at."""
    os.kill(controller.pid, signal.SIGSTOP)
    os.kill(core_pid(), signal.SIGKILL)
    until(lambda: not Path('/sys/class/net', tun).exists(), 5, 'the TUN to go')


uplink, lan_dev = route_device(upstream), route_device(lan)
first = start()
assert status() == 0
core = core_pid()
credentials = dict(line.split(':', 1) for line in Path(f'/proc/{core}/status').read_text().splitlines())
assert int(credentials['CapBnd'], 16) == 1 << 12 | 1 << 13 and int(credentials['NoNewPrivs']) == 1, credentials
# What the core was started with, for docker-tun-status to compare: the configuration and the binary.
record = Path('/run/docker-tun.loaded').read_text().split()
assert record == [hashlib.sha256(path.read_bytes()).hexdigest() for path in (CONFIG, CORE)], record

# A configuration that sshd rejects, as after an edit with a typo and a reload: SSH closes, the core
# and the entrypoint stay, status fails, and SSH opens again once the file is repaired.
typo = Path('/etc/ssh/sshd_config.d/zz-docker-cycle.conf')
typo.write_text('PasswordAuthentification no\n')
os.kill(int(Path('/run/sshd.pid').read_text()), signal.SIGHUP)
until(lambda: not banner(), 10, 'sshd to go', first)
assert first.poll() is None and forwarding() and core_pid() == core and status() == 1
typo.unlink()
until(banner, 30, 'sshd after the repair', first)
assert forwarding() and status() == 0

# Outage: public refused for root and others, TCP and UDP; LAN, upstream and SSH unaffected.
fail_core(first)
assert blocked()
assert route_device(lan) == lan_dev and route_device(upstream) == uplink and banner()
table = ip_json('route', 'show', 'table', '2022')
assert len(table) == 1 and str(table[0].get('type')) == '7' and table[0]['dst'] == 'default', table
assert status() == 1
# Controls: without the terminal rule, or without the guard, the same lookup would go out directly.
ip('rule', 'del', 'priority', '110')
assert route_device(public) == uplink
ip('rule', 'add', 'priority', '110', 'lookup', '2022')
assert blocked()
ip('route', 'del', 'unreachable', 'default', 'table', '2022', 'metric', '32767')
assert route_device(public) == uplink

# In-place recovery puts the guard back and keeps the same entrypoint.
os.kill(first.pid, signal.SIGCONT)
until(forwarding, 30, 'recovery', first)
assert first.poll() is None and core_pid() != core and status() == 0

# A core that cannot start: SSH stays, public stays refused, and it recovers by itself.
fail_core(first)
CORE.rename(CORE.with_suffix('.off'))
os.kill(first.pid, signal.SIGCONT)
time.sleep(8)
assert first.poll() is None and banner() and blocked()
CORE.with_suffix('.off').rename(CORE)
until(forwarding, 60, 'recovery after a failed start', first)
assert status() == 0

stop(first)
second = start()
assert status() == 0
stop(second)

# A configuration that cannot be read, or that takes a subnet in use, at boot: the same, until it is repaired.
good = CONFIG.read_text()
taken = json.loads(good)
address = ip_json('address', 'show', 'dev', uplink)[0]['addr_info'][0]
for inbound in taken['inbounds']:
    if inbound['type'] == 'tun':
        inbound['address'] = [f"{address['local']}/{address['prefixlen']}"]
for broken in (good[:-3], json.dumps(taken)):
    CONFIG.write_text(broken)
    controller = subprocess.Popen(ENTRY)
    until(banner, 30, 'SSH without a usable configuration', controller)
    assert blocked() and route_device(lan) == lan_dev and status() != 0
    CONFIG.write_text(good)
    until(forwarding, 60, 'recovery after a repaired configuration', controller)
    assert status() == 0
    stop(controller)
print('PASS: fail-closed outage with controls, in-place recovery, SSH through a core that cannot start and '
      'through a broken configuration, sshd configuration repaired in place, restart in the same namespace')
PY
