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
import ctypes
import errno
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import socket
import struct
import subprocess
import time

ENTRY = ['/bin/bash', '/usr/local/sbin/docker-tun-entrypoint']
STATUS = ['/usr/bin/python3', '-I', '/usr/local/bin/docker-tun-status', '--local']
CORE = Path('/usr/local/bin/sing-box')
CONFIG = Path('/etc/sing-box/docker-tun.json')
RUNNING = Path('/run/docker-tun.json')
STATE = Path('/run/docker-tun.state')
UNREACHABLE = {errno.ENETUNREACH, errno.EHOSTUNREACH}
NOBODY = 65534
CORE_ID = 990                   # docker-tun-core, the core's own UID and GID
EGRESS = 'docker-tun-egress'    # the chain that OUTPUT jumps to first
NO_FORWARD = 'docker-tun-forward'   # the chain that FORWARD jumps to first
CAPABILITIES = 1 << 12
LIBC = ctypes.CDLL(None, use_errno=True)
# What this revision needs of the image itself, which upgrade.sh cannot bring.
try:
    account = pwd.getpwnam('docker-tun-core')
except KeyError:
    account = None
lacking = [what for what, missing in (
    ('iptables（/usr/sbin/iptables-legacy-restore）', not Path('/usr/sbin/iptables-legacy-restore').exists()),
    ('UID、GID 为 990 的账号 docker-tun-core', not account or (account.pw_uid, account.pw_gid) != (CORE_ID, CORE_ID)))
    if missing]
if lacking:
    raise SystemExit('docker-cycle: 镜像里没有' + '和'.join(lacking) + '。这一版要求镜像自带它们，upgrade.sh 带不进去：'
                     '请按 README「重建镜像」先在现有容器里准备好，再用 rebuild.sh 重建')
# What it needs of the host: a container sees the host's kernel, and cannot load modules into it.
if not Path('/proc/net/ip_tables_names').exists():
    raise SystemExit('docker-cycle: 宿主内核没有加载 ip_tables，出站过滤装不上：先在宿主执行 sudo modprobe ip_tables，'
                     '并写进 /etc/modules-load.d/ 让开机自动加载')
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
tun, tun_address, upstream, _ = fields
public = '203.0.113.7' if upstream != '203.0.113.7' else '203.0.113.8'
direct_cidrs = subprocess.check_output(
    ['/usr/bin/python3', '-I', '/usr/local/lib/docker-tun/policy.py', 'direct-cidrs'], text=True).split()
direct = tuple(map(ipaddress.IPv4Network, direct_cidrs))
tun_network = ipaddress.ip_interface(tun_address).network
local_addresses = {entry['local'] for link in json.loads(
    subprocess.check_output(['ip', '-j', '-4', 'addr', 'show'], text=True))
    for entry in link.get('addr_info', [])}
preferred = ipaddress.IPv4Address('192.168.1.1')
lan = None
for network in sorted(direct, key=lambda net: preferred not in net):
    start = 1 if network.prefixlen < 31 else 0
    first, last = network[start], network[-1 - start]
    for offset in range(min(len(local_addresses) + 1, network.num_addresses)):
        for target in (preferred, first + offset, last - offset):
            if (first <= target <= last and str(target) not in local_addresses
                    and str(target) != upstream and target not in tun_network
                    and not (target.is_multicast or target.is_loopback or target.is_reserved
                            or target.is_unspecified)):
                lan = str(target)
                break
        if lan:
            break
    if lan:
        break
if lan is None:
    raise SystemExit('docker-cycle: policy.py has no suitable direct unicast test address')


def ip(*args):
    subprocess.run(['ip', '-4', *args], check=True)


def ip_json(*args):
    return json.loads(subprocess.check_output(['ip', '-j', '-N', '-4', *args], text=True))


def route_device(destination):
    result = subprocess.run(['ip', '-j', '-4', 'route', 'get', destination], capture_output=True, text=True)
    return json.loads(result.stdout)[0]['dev'] if result.returncode == 0 else None


def status():
    """The exit status of docker-tun-status --local; what it printed stays in said_last, for a failed assertion."""
    global said_last
    result = subprocess.run(STATUS, capture_output=True, text=True)
    said_last = result.stdout + result.stderr
    return result.returncode


def said(label):
    """The line that docker-tun-status --local prints for one check."""
    lines = subprocess.run(STATUS, capture_output=True, text=True).stdout.splitlines()
    found = [line for line in lines if re.match(rf'\[\w+\] {label}：', line)]
    assert len(found) == 1, lines
    return found[0]


def expect(label, verdict):
    """The line of one check, which must begin with verdict: shown when it does not."""
    line = said(label)
    assert line.startswith(verdict), line
    return line


def state():
    try:
        return STATE.read_text().split()
    except FileNotFoundError:
        return []


def start_time(pid):
    return Path(f'/proc/{pid}/stat').read_text().rpartition(') ')[2].split()[19]


def ifindex():
    return int(Path('/sys/class/net', tun, 'ifindex').read_text())


def checksum(data):
    """The Internet checksum (RFC 1071) of data of even length."""
    total = sum(struct.unpack(f'!{len(data) // 2}H', data))
    total = (total >> 16) + (total & 0xffff)
    total += total >> 16
    return ~total & 0xffff


def echo_answered(address, seconds=1):
    """Whether an ICMP echo to address comes back with its payload. SOCKS5 cannot carry ICMP: an answer
    from a public address through the TUN is the core's own, and would show an outage as online."""
    payload = os.urandom(16)
    packet = struct.pack('!BBHHH', 8, 0, 0, os.getpid() & 0xffff, 1) + payload
    packet = packet[:2] + struct.pack('!H', checksum(packet)) + packet[4:]
    with socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP) as raw:
        raw.connect((address, 0))           # only what comes from that address
        try:
            raw.send(packet)
        except OSError:
            return False
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            raw.settimeout(max(0.01, deadline - time.monotonic()))
            try:
                data = raw.recv(2048)
            except OSError:
                return False
            icmp = data[(data[0] & 15) * 4:]
            if icmp[:1] == b'\0' and icmp[8:] == payload:
                return True
    return False


def dns_hijacked(address, kind, port=53):
    """Whether a DNS query to address:port over UDP or TCP is hijacked and answered by the core."""
    query = b'\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00\x03dns\x05cycle\x04test\x00\x00\x01\x00\x01'
    try:
        with socket.socket(socket.AF_INET, kind) as client:
            client.settimeout(3)
            client.connect((address, port))
            if kind == socket.SOCK_STREAM:
                client.sendall(struct.pack('!H', len(query)) + query)
                with client.makefile('rb') as reader:
                    head = reader.read(2)
                    reply = reader.read(struct.unpack('!H', head)[0]) if len(head) == 2 else b''
            else:
                client.send(query)
                reply = client.recv(512)
    except OSError:
        return False
    return (len(reply) >= len(query) + 16 and reply[:2] == b'\x12\x34'
            and not reply[3] & 15 and reply[-4:] == socket.inet_aton('198.51.100.53'))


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


def as_core(function, *args):
    """function(*args) with the core's file-system IDs, which is how a process of its own account sees it: root
    without CAP_SYS_PTRACE (and this container has none, like the real one) may not read the descriptors of another
    user's process, and its own account may only while the core is dumpable. Per thread; this test has one."""
    LIBC.setfsgid(CORE_ID)
    LIBC.setfsuid(CORE_ID)
    try:
        # Each call returns the IDs it found: the second one shows whether the first took effect.
        assert (LIBC.setfsgid(CORE_ID), LIBC.setfsuid(CORE_ID)) == (CORE_ID, CORE_ID)
        return function(*args)
    finally:
        LIBC.setfsuid(0)
        LIBC.setfsgid(0)


def core_pid():
    """By its command line: a root without CAP_SYS_PTRACE cannot read the exe link of another user's process."""
    pids = []
    for cmdline in Path('/proc').glob('[0-9]*/cmdline'):
        try:
            if cmdline.read_bytes().split(b'\0')[0] == str(CORE).encode():
                pids.append(int(cmdline.parent.name))
        except (FileNotFoundError, ProcessLookupError):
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
assert status() == 0, said_last
core = core_pid()
credentials = {key: value.split() for key, value in
               (line.split(':', 1) for line in Path(f'/proc/{core}/status').read_text().splitlines())}
# An account of its own, by number, with NET_ADMIN alone, kept past exec as an ambient capability.
assert credentials['Uid'] == credentials['Gid'] == [str(CORE_ID)] * 4 and credentials['Groups'] == [], credentials
assert [int(credentials[key][0], 16) for key in ('CapInh', 'CapPrm', 'CapEff', 'CapBnd', 'CapAmb')] == \
    [CAPABILITIES] * 5 and credentials['NoNewPrivs'] == ['1'], credentials
# What the core was started with, for docker-tun-status to compare: the configuration and the binary. The
# core reads the copy that config.py accepted, on stdin.
record = Path('/run/docker-tun.loaded').read_text().split()
assert record == [hashlib.sha256(path.read_bytes()).hexdigest() for path in (CONFIG, CORE)], record
assert RUNNING.read_bytes() == CONFIG.read_bytes() and RUNNING.stat().st_mode & 0o777 == 0o600
assert Path(f'/proc/{core}/cmdline').read_bytes().split(b'\0')[1:4] == [b'run', b'-c', b'stdin']
# Its stdin is that copy itself, not the file it was made from (here the two hold the same bytes). Read as the
# core's own account, which may while the core is dumpable, as setpriv leaves it (/proc/PID/fd is root's if not).
assert Path(f'/proc/{core}/fd').stat().st_uid == CORE_ID
stdin, running = as_core(os.stat, f'/proc/{core}/fd/0'), RUNNING.stat()
assert (stdin.st_dev, stdin.st_ino) == (running.st_dev, running.st_ino), os.readlink(f'/proc/{core}/fd/0')
assert state() == ['ready', str(core), start_time(core)], state()
expect('核心进程', '[PASS]')
# A public echo gets no answer: the core rejects ICMP rather than answer it itself.
assert route_device(public) == tun and not echo_answered(public)
expect('出站过滤', '[PASS]')
# A SIGHUP cannot make the core read its configuration again, which would make the TUN anew without
# the route in table 2022: it logs that stdin cannot be read twice, and goes on as it was.
index = ifindex()
os.kill(core, signal.SIGHUP)
time.sleep(2)
code = status()
assert (core_pid(), ifindex(), forwarding(), code) == (core, index, True, 0), said_last

# A configuration that sshd rejects, as after an edit with a typo and a reload: SSH closes, the core
# and the entrypoint stay, status fails, and SSH opens again once the file is repaired.
typo = Path('/etc/ssh/sshd_config.d/zz-docker-cycle.conf')
typo.write_text('PasswordAuthentification no\n')
os.kill(int(Path('/run/sshd.pid').read_text()), signal.SIGHUP)
until(lambda: not banner(), 10, 'sshd to go', first)
code = status()
assert (first.poll(), forwarding(), core_pid(), code) == (None, True, core, 1), said_last
# Through at least one retry of the entrypoint (every 10 s): sshd -t rejects the file there, and SSH stays closed.
time.sleep(13)
assert first.poll() is None and not banner(), (first.returncode, banner())
expect('SSH 服务', '[FAIL]')
typo.unlink()
until(banner, 30, 'sshd after the repair', first)
code = status()
assert (forwarding(), code) == (True, 0), said_last

# Outage: public refused for root and others, TCP and UDP; LAN, upstream and SSH unaffected.
fail_core(first)
assert blocked()
assert route_device(lan) == lan_dev and route_device(upstream) == uplink and banner()
table = ip_json('route', 'show', 'table', '2022')
assert len(table) == 1 and str(table[0].get('type')) == '7' and table[0]['dst'] == 'default', table
assert status() == 1, said_last
assert re.search(r'^\[FAIL\] 公网路由：\S+ 被拒（内核：No route to host）', said('公网路由'))
assert '退出' in expect('核心进程', '[FAIL]')
# Only inspect the filter in these controls; no traffic to the shared bridge is needed.
for hook, chain in (('OUTPUT', EGRESS), ('FORWARD', NO_FORWARD)):
    subprocess.run(['/usr/sbin/iptables-legacy', '-D', hook, '-j', chain], check=True)
    problem = expect('出站过滤', '[FAIL]')
    assert f'{hook} does not jump to {chain} first' in problem, problem
# Controls: without the terminal rule, or without the guard, the same lookup would go out directly.
ip('rule', 'del', 'priority', '110')
assert route_device(public) == uplink
assert f'会从 {uplink} 直连' in said('公网路由')
ip('rule', 'add', 'priority', '110', 'lookup', '2022')
assert blocked()
ip('route', 'del', 'unreachable', 'default', 'table', '2022', 'metric', '32767')
assert route_device(public) == uplink
assert f'会从 {uplink} 直连' in said('公网路由')

# In-place recovery puts the guard back and keeps the same entrypoint: within the longest pause between two starts
# (30 s), and the egress filter with it.
os.kill(first.pid, signal.SIGCONT)
until(forwarding, 45, 'recovery', first)
until(lambda: state()[:2] == ['ready', str(core_pid())], 5, 'the state of the new core', first)
code = status()
assert first.poll() is None and core_pid() != core and code == 0, (first.poll(), core, said_last)
# The restart put the egress filter back with the rest of the policy.
expect('出站过滤', '[PASS]')

# A core that cannot start: SSH stays, public stays refused, and it recovers by itself.
fail_core(first)
CORE.rename(CORE.with_suffix('.off'))
os.kill(first.pid, signal.SIGCONT)
time.sleep(8)
assert first.poll() is None and banner() and blocked()
until(lambda: state()[:1] == ['down'] and state()[3:] == ['check', '-'], 10, 'the failed step', first)
until(lambda: 'sing-box check 没有通过' in said('核心进程'), 10, 'the failed step in the status', first)
CORE.with_suffix('.off').rename(CORE)
until(lambda: forwarding() and state()[:1] == ['ready'], 60, 'recovery after a failed start', first)
assert status() == 0, said_last

stop(first)
good = CONFIG.read_text()
# Both UDP 53 and TCP 53 on the TUN must reach hijack-dns: a predefined rule lets the core answer offline.
with_dns = json.loads(good)
with_dns['dns']['rules'] = [{'domain': ['dns.cycle.test'], 'action': 'predefined', 'rcode': 'NOERROR',
                             'answer': ['dns.cycle.test. IN A 198.51.100.53']},
                            *(with_dns['dns'].get('rules') or [])]
CONFIG.write_text(json.dumps(with_dns))
second = start()
assert status() == 0, said_last
assert dns_hijacked(public, socket.SOCK_DGRAM), 'UDP 53 on the TUN was not hijacked by the core'
assert dns_hijacked(public, socket.SOCK_STREAM), 'TCP 53 on the TUN was not hijacked by the core'
# And nothing else: a hijack that names no port takes ordinary traffic too (measured on 8443).
assert not dns_hijacked(public, socket.SOCK_DGRAM, 8443), 'UDP 8443 on the TUN was hijacked as DNS'
assert not dns_hijacked(public, socket.SOCK_STREAM, 8443), 'TCP 8443 on the TUN was hijacked as DNS'
stop(second)
CONFIG.write_text(good)

# Control for the ICMP assertion: the same core without the reject rule, started by hand (config.py
# refuses such a configuration), answers the same echo itself, as measured on WSL with this core.
loose = json.loads(good)
loose['route']['rules'] = [rule for rule in loose['route']['rules'] if rule.get('action') != 'reject']
Path('/run/docker-cycle-icmp.json').write_text(json.dumps(loose))
control = subprocess.Popen([str(CORE), 'run', '-c', '/run/docker-cycle-icmp.json'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    until(lambda: any('UP' in link.get('flags', []) for link in ip_json('link', 'show')
                      if link.get('ifname') == tun), 10, 'the TUN of the control core')
    ip('route', 'replace', 'default', 'dev', tun, 'table', '2022', 'metric', '10')
    assert route_device(public) == tun, ip_json('route', 'show', 'table', '2022')
    assert echo_answered(public), ('control: the core without the ICMP reject did not answer the echo, '
                                   'so the assertion that public ICMP goes unanswered proves nothing here')
finally:
    control.terminate()
    control.wait(timeout=10)
until(lambda: not Path('/sys/class/net', tun).exists(), 5, 'the TUN of the control core to go')

# A configuration that cannot be read, or that takes a subnet in use, at boot: the same, until it is repaired.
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
    until(lambda: forwarding() and state()[:1] == ['ready'], 60, 'recovery after a repaired configuration', controller)
    assert status() == 0, said_last
    stop(controller)
print('PASS: fail-closed outage with controls, in-place recovery, SSH through a core that cannot start and '
      'through a broken configuration, sshd configuration refused through a retry and repaired in place, restart in '
      'the same namespace, the core as UID 990 with NET_ADMIN alone, configuration on stdin (0600) and a '
      'SIGHUP that changes nothing, missing OUTPUT and FORWARD jumps diagnosed separately, '
      'the filter put back on restart, UDP and TCP 53 hijacked on the TUN and 8443 not, public ICMP unanswered with its '
      'control, the state of the core and the wording of refused and direct routes')
PY
