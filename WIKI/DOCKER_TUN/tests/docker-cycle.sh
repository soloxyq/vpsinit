#!/bin/bash
# Run on the Docker host against an image built from this revision.
set -euo pipefail
if (( $# != 1 )); then
    echo "Usage: bash $0 LOCAL_IMAGE_TAG" >&2
    exit 2
fi

# This container owns a fresh bridge namespace. No shared namespace, volume or published port.
docker run --rm -i --pull=never --network bridge --init --restart=no \
    --device=/dev/net/tun --cap-add=NET_ADMIN --dns 8.8.8.8 \
    --sysctl net.ipv6.conf.all.disable_ipv6=1 --sysctl net.ipv6.conf.default.disable_ipv6=1 \
    --entrypoint /usr/bin/python3 "$1" -I -u - <<'PY'
import errno
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import time

entry = '/usr/local/sbin/docker-tun-entrypoint'
fields = subprocess.check_output(
    ['/usr/bin/python3', '-I', '/usr/local/lib/docker-tun/config.py', '/etc/sing-box/docker-tun.json'],
    text=True).split()
tun, _, upstream, _ = fields
public = '203.0.113.7' if upstream != '203.0.113.7' else '203.0.113.8'


def route_device(destination):
    raw = subprocess.check_output(['ip', '-j', '-4', 'route', 'get', destination], text=True)
    return json.loads(raw)[0]['dev']


def start():
    controller = subprocess.Popen([entry])
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if controller.poll() is not None:
            raise RuntimeError(f'entrypoint exited before SSH readiness: {controller.returncode}')
        try:
            with socket.create_connection(('127.0.0.1', 22), timeout=1) as peer:
                with peer.makefile('rb') as reader:
                    if reader.readline(256).startswith(b'SSH-'):
                        return controller
        except OSError:
            pass
        time.sleep(0.2)
    raise RuntimeError('timed out waiting for SSH')


def kill_core():
    pids = []
    for exe in Path('/proc').glob('[0-9]*/exe'):
        try:
            if os.readlink(exe) == '/usr/local/bin/sing-box':
                pids.append(int(exe.parent.name))
        except (FileNotFoundError, PermissionError):
            continue
    assert len(pids) == 1, pids
    os.kill(pids[0], signal.SIGKILL)


uplink = route_device(upstream)
lan = '10.0.0.1'
lan_dev = route_device(lan)
first = start()
assert route_device(public) == tun and route_device(upstream) == uplink and route_device(lan) == lan_dev
kill_core()
assert first.wait(timeout=10) != 0
assert not Path('/sys/class/net', tun).exists()
assert route_device(lan) == lan_dev and route_device(upstream) == uplink
fallback = json.loads(subprocess.check_output(['ip', '-j', '-4', 'route', 'show', 'table', '2022'], text=True))
assert len(fallback) == 1 and fallback[0].get('type') == 'unreachable' and fallback[0]['dst'] == 'default', fallback
rules = json.loads(subprocess.check_output(['ip', '-j', '-N', '-4', 'rule', 'show'], text=True))
terminal = [rule for rule in rules if rule['priority'] == 110]
assert len(terminal) == 1 and str(terminal[0].get('table')) == '2022', terminal
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as peer:
    peer.settimeout(1)
    blocked = peer.connect_ex((public, 443))
    assert blocked in (errno.ENETUNREACH, errno.EHOSTUNREACH), f'expected unreachable, got {blocked}'

second = start()
assert route_device(public) == tun and route_device(upstream) == uplink and route_device(lan) == lan_dev
second.terminate()
second.wait(timeout=10)
print('PASS: SSH startup, LAN/TUN routing, fail-closed public socket and restart in the same namespace')
PY
