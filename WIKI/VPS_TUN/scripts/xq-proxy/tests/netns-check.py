#!/usr/bin/python3 -I
"""Packet- and route-level regression tests in a fresh disposable network namespace.

Run: sudo unshare --net python3 -I tests/netns-check.py              (every group)
 or: unshare --user --map-root-user --net python3 -I tests/netns-check.py
     (rootless: the groups that need no second real UID)
The test refuses the host network, never touches resolv.conf, and never starts,
stops or resets a unit: systemctl is simulated (the core is inactive; its MainPID is 0
unless a group names a test listener as the core's main process) and any other
systemctl call fails the test. The only lifecycle methods called are on() and attach(),
on their refusing paths. Every controller file path is redirected to a private
temporary directory, and any controller write outside it fails the test. Sockets,
devices, rules, routes and sysctls exist only in the caller-created namespace; the
Karing stand-in has a network namespace of its own behind a veth pair, and so has the
LAN host the forwarding group routes for (mode-independent: no UID is involved). It
first prints the sha256 of the controller it loads and of itself.

Rootless, uid 0 is the only UID of the user namespace. The DNS groups that need the
core and applications as different real UIDs are skipped; the routing groups take
uid 0 as the core and ask the kernel's route lookup for uid 23456 as an application
(unmapped there, so outside every uidrange, as any application UID is); the guard
group records an unmapped core UID, so that every test process is an application.
The core-connection group takes uid 0 as the core and then, with the guard reloaded
for an unmapped core UID, as an application, in both modes. The DNS entry group
records an unmapped core UID rootless, and for its closing tests alone takes out the
one rule that drops answers from other UIDs' sockets (as root it runs the guard as
generated, the entry as the core UID).

The DNS entry is a privileged port. The core binds it with the CAP_NET_BIND_SERVICE
its unit gives it; a test process that has dropped root has no capability, so as root
the namespace's ip_unprivileged_port_start is lowered only while such a process binds
the entry, and put back at once (rootless, uid 0 holds the capability in its own
namespace). The privileged-entry group shows the port refused to a process without the
capability, both ways; the entry-migration group moves real mappings off the old,
unprivileged entry 127.0.0.1:1053 as ON does. The block-only group has the kernel leave in
the DNS zone, through a real TUN, the one flow of this feature that no mark or entry tells:
an orphaned TCP query's last ACK under the block-only guard (uid 0 is the core, both modes).
"""
import contextlib
import errno
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import select
import socket
import struct
import subprocess
import sys
import syslog
import tempfile
import threading
import time

BASE = Path(__file__).resolve().parents[1]
IP = '/usr/sbin/ip'
NFT = '/usr/sbin/nft'
CORE_UID = 999
APP_UID = 23456
OTHER_UID = 23457
WSL_DNS = '10.255.255.254'
PUBLIC_DNS = '203.0.113.53'
HOST = '198.18.0.1'
TABLE = 'xq_proxy'
NOBODY = 23458                  # a core UID that no test process has
PUBLIC = '203.0.113.10'
PUBLIC6 = '2001:db8::1'
US = '198.18.0.2'               # this side of test-wan; Karing's stand-in is HOST at its other end
ELSEWHERE = '198.18.0.77'       # another address of Karing's host, beside HOST: not Karing
LAN_HOST = '192.0.2.2'          # a host of a LAN behind this WSL, at the other end of test-lan
CONNTRACK = '/usr/sbin/conntrack'
SIOCOUTQNSD = 0x894B            # bytes a TCP socket has not sent yet
SYSTEMD = {'main_pid': '0'}     # the MainPID the simulated core unit reports
# The capabilities the simulated core unit has, as systemctl show prints them.
CORE_CAPS = 'cap_net_bind_service cap_net_admin cap_net_raw'
LEGACY_PORT = 1053              # the entry of every controller before the privileged one
PORT_START = {}                 # the namespace's ip_unprivileged_port_start as main() found it
SETPRIV = '/usr/bin/setpriv'
# One TCP and one UDP bind of 127.0.0.1:port: 'bound', or the errno.
BIND = r'''
import json,os,socket,sys
uid,port=int(sys.argv[1]),int(sys.argv[2])
if uid != os.getuid(): os.setgroups([]); os.setgid(uid); os.setuid(uid)
result={}
for name,kind in (('udp',socket.SOCK_DGRAM),('tcp',socket.SOCK_STREAM)):
    s=socket.socket(socket.AF_INET,kind)
    # As servers do: a closed connection of an earlier test in TIME_WAIT on the port is no conflict.
    if kind==socket.SOCK_STREAM: s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
    try: s.bind(('127.0.0.1',port)); result[name]='bound'
    except OSError as exc: result[name]=exc.errno
    s.close()
print(json.dumps(result))
'''
TUNSETIFF = 0x400454ca
IFF_TUN_NO_PI = 0x0001 | 0x1000
# rtnetlink, for the kernel's own route lookup by errno rather than by ip's words for it.
RTM_GETROUTE, NLMSG_ERROR, NLM_F_REQUEST = 26, 2, 1
RTA_DST, RTA_UID = 1, 25
USAGE = ('use sudo unshare --net python3 -I tests/netns-check.py, or rootless '
         'unshare --user --map-root-user --net python3 -I tests/netns-check.py')


def run(args, *, data=None, check=True):
    r = subprocess.run(args, input=data, capture_output=True, text=True, timeout=15)
    if check and r.returncode:
        raise RuntimeError(f'{args!r}: exit {r.returncode}\n{r.stdout}\n{r.stderr}')
    return r.stdout


def read_line(process, timeout=4):
    ready, _, _ = select.select([process.stdout], [], [], timeout)
    if not ready:
        raise RuntimeError('Probe/echo process did not respond within timeout')
    line = process.stdout.readline()
    if not line:
        raise RuntimeError('Probe/echo process exited: ' + process.stderr.read())
    return json.loads(line)


ECHO = r'''
import json,os,socket,sys,threading
uid,addr,port,label=sys.argv[1:]
if int(uid) != os.getuid(): os.setgroups([]); os.setgid(int(uid)); os.setuid(int(uid))
udp=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
udp.bind((addr,int(port)))
tcp=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
tcp.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
tcp.bind((addr,int(port))); tcp.listen()
def udp_loop():
    while True:
        data,peer=udp.recvfrom(4096)
        udp.sendto(label.encode()+b':'+data,peer)
threading.Thread(target=udp_loop,daemon=True).start()
print(json.dumps({'ready':label}),flush=True)
while True:
    conn,peer=tcp.accept()
    with conn:
        conn.settimeout(2)
        data=conn.recv(4096)
        if data: conn.sendall(label.encode()+b':'+data)
'''

PROBE = r'''
import errno,json,os,socket,sys,time
uid,dest,port,tcp,source,sport,device,persistent=sys.argv[1:]
if int(uid) != os.getuid(): os.setgroups([]); os.setgid(int(uid)); os.setuid(int(uid))
s=socket.socket(socket.AF_INET,socket.SOCK_STREAM if int(tcp) else socket.SOCK_DGRAM)
s.settimeout(0.7)
if device != '-': s.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,device.encode()+b'\0')
if source != '-' or int(sport): s.bind(('0.0.0.0' if source == '-' else source,int(sport)))
connected=False
def probe():
    global connected
    result={}
    try:
        if not connected: s.connect((dest,int(port))); connected=True
        s.sendall(b'query')
        result['reply']=s.recv(4096).decode()
        result['peer']=s.getpeername()
    except OSError as exc:
        result.update(reply=None,error=type(exc).__name__,errno=exc.errno)
    result['source']=s.getsockname()
    return result
if int(persistent):
    print(json.dumps({'ready':True}),flush=True)
    for line in sys.stdin:
        if line.strip() == 'stop': break
        if line.strip() == 'drain_rejection':
            # An nft REJECT can fail send() immediately and also enqueue an
            # asynchronous ICMP error on this same connected UDP socket. Consume
            # only the known shutdown-stage error before testing restored DNS.
            time.sleep(0.1)
            errors=[]
            pending=s.getsockopt(socket.SOL_SOCKET,socket.SO_ERROR)
            if pending: errors.append(pending)
            previous=s.gettimeout(); s.setblocking(False)
            try:
                while True:
                    try:
                        data=s.recv(4096)
                        raise RuntimeError('Unexpected successful DNS response during guard-only shutdown: '+repr(data))
                    except BlockingIOError: break
                    except OSError as exc: errors.append(exc.errno)
            finally: s.settimeout(previous)
            if any(code not in (errno.EPERM,errno.EACCES,errno.EHOSTUNREACH,errno.ENETUNREACH) for code in errors):
                raise RuntimeError('Unexpected pending socket error: '+repr(errors))
            print(json.dumps({'drained_rejection_errors':errors}),flush=True)
            continue
        print(json.dumps(probe()),flush=True)
else:
    print(json.dumps(probe()),flush=True)
s.close()
'''


# Karing's SOCKS port in a network namespace of its own, at the other end of test-wan: what
# the guard lets out arrives here, and this reports what arrived. The same host has a second
# address (ELSEWHERE) with nothing listening: what reaches it is refused by its kernel. Its way
# back to anyone else (a LAN host this WSL forwards for) is this side, or its reverse-path check
# would drop what arrives from there before the forwarding group could see it. A TCP connection is read
# to its end, answered with a FIN, and watched until it is closed (TCP_INFO state 7; 9 is
# LAST_ACK, still waiting for the other side's last ACK). UDP: one datagram, or one sent
# from 4066 to a port of ours with no socket, for the ICMP error our kernel answers with.
KARING = r'''
import json,os,socket,struct,subprocess,sys,time
os.unshare(os.CLONE_NEWNET)
print(json.dumps({'unshared':True}),flush=True)
sys.stdin.readline()
for command in (['link','set','lo','up'],['address','add','198.18.0.1/24','dev','karing0'],
                ['address','add','198.18.0.77/24','dev','karing0'],['link','set','karing0','up'],
                ['route','add','default','via','198.18.0.2']):
    subprocess.run(['/usr/sbin/ip',*command],check=True)
tcp=socket.socket(); tcp.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
tcp.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,4096)    # a small window: a closed socket still owes data
tcp.bind(('198.18.0.1',4066)); tcp.listen()
print(json.dumps({'ready':True}),flush=True)
for line in sys.stdin:
    command=json.loads(line)
    if command['op']=='tcp':
        conn,_=tcp.accept(); conn.settimeout(5)
        time.sleep(command['read_after'])
        received=0
        while chunk:=conn.recv(65536): received+=len(chunk)
        time.sleep(command['close_after'])
        conn.shutdown(socket.SHUT_WR)
        deadline=time.monotonic()+2
        while (info:=conn.getsockopt(socket.IPPROTO_TCP,socket.TCP_INFO,104))[0]!=7 and time.monotonic()<deadline:
            time.sleep(0.02)
        result={'state':info[0],'retransmits':struct.unpack_from('I',info,100)[0],'received':received}
        conn.close()
    else:
        udp=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); udp.bind(('198.18.0.1',4066))
        udp.settimeout(command['timeout'])
        if 'port' in command:
            udp.connect(('198.18.0.2',command['port'])); udp.send(b'late')
            try: udp.recv(64); result={'refused':False}
            except ConnectionRefusedError: result={'refused':True}
            except TimeoutError: result={'refused':False}
        else:
            print(json.dumps({'ready':True}),flush=True)
            try: result={'got':udp.recv(64).decode()}
            except TimeoutError: result={'got':None}
        udp.close()
    print(json.dumps(result),flush=True)
'''

# A host of a LAN behind this WSL (a container or VM bridge, a shared connection) in a network
# namespace of its own at the other end of test-lan, by this side as its gateway. It sends one
# datagram from a new socket when told to, then reports what comes back to that socket ('reply')
# or to its listener on 5300 ('listen').
LAN = r'''
import json,os,select,socket,subprocess,sys
os.unshare(os.CLONE_NEWNET)
print(json.dumps({'unshared':True}),flush=True)
sys.stdin.readline()
for command in (['link','set','lo','up'],['address','add','192.0.2.2/24','dev','lan0'],['link','set','lan0','up'],
                ['route','add','default','via','192.0.2.1']):
    subprocess.run(['/usr/sbin/ip',*command],check=True)
listener=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); listener.bind(('192.0.2.2',5300))
print(json.dumps({'ready':True}),flush=True)
sent=None
for line in sys.stdin:
    command=json.loads(line)
    if command['op']=='send':
        sent=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); sent.bind(('192.0.2.2',0))
        sent.sendto(b'lan',(command['to'],command['port']))
        result={'sport':sent.getsockname()[1]}
    else:
        s=sent if command['op']=='reply' else listener
        ready=select.select([s],[],[],command['timeout'])[0]
        result={'got':s.recv(64).decode() if ready else None}
    print(json.dumps(result),flush=True)
'''

# The DNS entry as a server (sing-box's direct inbound): one TCP query per line on stdin,
# answered; then either it closes at once, or the client closes first and it closes after.
# Either way it closes as a DNS server does: the kernel sends what follows for it.
ENTRY = r'''
import json,os,socket,sys
uid,port=int(sys.argv[1]),int(sys.argv[2])
if uid != os.getuid(): os.setgroups([]); os.setgid(uid); os.setuid(uid)
tcp=socket.socket(); tcp.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
tcp.bind(('127.0.0.1',port)); tcp.listen()
print(json.dumps({'ready':True}),flush=True)
for line in sys.stdin:
    first=line.strip()
    conn,_=tcp.accept(); conn.settimeout(3)
    conn.sendall(b'answer:'+conn.recv(4096))
    if first=='client':
        while conn.recv(4096): pass
    conn.close()
    print(json.dumps({'served':first}),flush=True)
'''

CLIENT = r'''
import json,os,socket,sys
uid,first=int(sys.argv[1]),sys.argv[2]
if uid != os.getuid(): os.setgroups([]); os.setgid(uid); os.setuid(uid)
s=socket.socket(); s.settimeout(3)
s.connect(('10.255.255.254',53)); s.sendall(b'query'); reply=s.recv(4096)
if first=='server':
    while s.recv(4096): pass
s.close()
print(json.dumps({'reply':reply.decode()}),flush=True)
'''

# The old entry 127.0.0.1:1053, which any user may hold: it answers like the old core and
# reports every datagram it receives.
OLD_ENTRY = r'''
import json,os,socket,sys
uid,port=int(sys.argv[1]),int(sys.argv[2])
if uid != os.getuid(): os.setgroups([]); os.setgid(uid); os.setuid(uid)
udp=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); udp.bind(('127.0.0.1',port))
print(json.dumps({'ready':True}),flush=True)
while True:
    data,peer=udp.recvfrom(4096)
    udp.sendto(b'old-entry:'+data,peer)
    print(json.dumps({'got':data.decode()}),flush=True)
'''

# TCP and UDP on the IPv6 wildcard, dual-stack: IPv4 to any local address on the port reaches it.
DUAL_STACK = r'''
import json,os,socket,sys
uid,port=int(sys.argv[1]),int(sys.argv[2])
if uid != os.getuid(): os.setgroups([]); os.setgid(uid); os.setuid(uid)
held=[]
for kind in (socket.SOCK_DGRAM,socket.SOCK_STREAM):
    s=socket.socket(socket.AF_INET6,kind); s.setsockopt(socket.IPPROTO_IPV6,socket.IPV6_V6ONLY,0)
    if kind==socket.SOCK_STREAM: s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)    # as servers do
    s.bind(('::',port))
    if kind==socket.SOCK_STREAM: s.listen()
    held.append(s)
print(json.dumps({'ready':True}),flush=True)
sys.stdin.read()
'''


@contextlib.contextmanager
def entry_bindable(uid, port):
    """While a test process of uid binds port: what the core's CAP_NET_BIND_SERVICE gives it.

    uid 0 holds the capability (as root, and rootless in its own namespace). Any other UID
    has none once it drops root: below the namespace's ip_unprivileged_port_start it may
    bind only while that is lowered, which it is for the bind alone and then put back.
    """
    if uid == 0 or port >= int(sysctl('ipv4/ip_unprivileged_port_start')):
        yield
        return
    set_sysctl('ipv4/ip_unprivileged_port_start', '0')
    try:
        yield
    finally:
        set_sysctl('ipv4/ip_unprivileged_port_start', PORT_START['value'])


def echo(uid, address, port, label):
    with entry_bindable(uid, port):
        p = subprocess.Popen([sys.executable, '-I', '-u', '-c', ECHO, str(uid),
                              address, str(port), label], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
        assert read_line(p) == {'ready': label}
    return p


def probe(uid, address, port=53, *, tcp=False, source='-', sport=0, device='-'):
    return json.loads(run([sys.executable, '-I', '-c', PROBE, str(uid), address,
                           str(port), str(int(tcp)), source, str(sport), device, '0']))


def expect(result, label, context):
    expected = None if label is None else label + ':query'
    assert result.get('reply') == expected, f'{context}: {result!r}, expected {expected!r}'


def last_rule_hits(chain='output'):
    """The packet counter of the last rule of chain: the guard's final reject."""
    data = json.loads(run([NFT, '-j', 'list', 'chain', 'inet', TABLE, chain]))
    last = [item['rule'] for item in data['nftables'] if 'rule' in item][-1]
    assert any('reject' in expression for expression in last['expr']), last
    return sum(expression['counter']['packets'] for expression in last['expr'] if 'counter' in expression)


def reject_hits(chain='output'):
    data = json.loads(run([NFT, '-j', 'list', 'chain', 'inet', TABLE, chain]))
    count = 0
    for item in data.get('nftables', []):
        expressions = item.get('rule', {}).get('expr', [])
        if any('reject' in expression for expression in expressions):
            count += sum(expression['counter']['packets']
                         for expression in expressions if 'counter' in expression)
    return count


class PersistentProbe:
    def __init__(self, uid, address, source):
        self.process = subprocess.Popen(
            [sys.executable, '-I', '-u', '-c', PROBE, str(uid), address, '53',
             '0', source, '0', '-', '1'], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert read_line(self.process) == {'ready': True}

    def query(self):
        self.process.stdin.write('probe\n')
        self.process.stdin.flush()
        return read_line(self.process)

    def drain_rejection(self):
        self.process.stdin.write('drain_rejection\n')
        self.process.stdin.flush()
        result = read_line(self.process)
        print('Known guard-only socket errors consumed:', result, flush=True)
        return result

    def close(self):
        if self.process.poll() is None:
            self.process.stdin.write('stop\n')
            self.process.stdin.flush()
            self.process.wait(timeout=3)


def initial_user_namespace():
    """True under sudo unshare --net, where every UID is real; False in a user namespace of our own."""
    return Path('/proc/self/uid_map').read_text().split() == ['0', '0', '4294967295']


def simulated_systemctl(args):
    """No unit runs in the namespace, and none may be started, stopped or reset from it."""
    if args[1:] == ['is-active', '--quiet', 'xq-proxy.service']:
        return subprocess.CompletedProcess(args, 3, '', '')
    if args[1:] == ['show', '--property=MainPID', '--value', 'xq-proxy.service']:
        return subprocess.CompletedProcess(args, 0, SYSTEMD['main_pid'] + '\n', '')
    if args[1:] == ['show', '--property=AmbientCapabilities', '--property=CapabilityBoundingSet', 'xq-proxy.service']:
        return subprocess.CompletedProcess(args, 0, f'CapabilityBoundingSet={CORE_CAPS}\nAmbientCapabilities={CORE_CAPS}\n', '')
    raise AssertionError('Unexpected systemctl call in network-only test: ' + repr(args))


def identify(full):
    """First of all, which controller this run tests and which revision of this test it is."""
    for label, path in (('controller', BASE / 'xq-proxyctl'), ('netns-check', Path(__file__).resolve())):
        print(f'{label}: {path} sha256 {hashlib.sha256(path.read_bytes()).hexdigest()}', flush=True)
    print('mode: ' + ('root (sudo unshare --net), every group' if full else
                      'rootless (unshare --user --map-root-user --net)'), flush=True)


def main():
    full = initial_user_namespace()
    identify(full)
    if os.geteuid() != 0:
        raise SystemExit('Refusing to run without root in the namespace: ' + USAGE)
    # In a user namespace of its own this process can change no network namespace but
    # the ones that user namespace owns; the only-lo check below refuses any not fresh.
    if full and os.stat('/proc/self/ns/net') == os.stat('/proc/1/ns/net'):
        raise SystemExit('Refusing host network: ' + USAGE)
    interfaces = json.loads(run([IP, '-j', 'link', 'show']))
    if [item['ifname'] for item in interfaces] != ['lo']:
        raise SystemExit('Refusing a non-fresh namespace (expected only lo)')
    PORT_START['value'] = sysctl('ipv4/ip_unprivileged_port_start')
    ctl = runpy.run_path(str(BASE / 'xq-proxyctl'))
    if int(PORT_START['value']) <= ctl['DNS_PORT']:
        raise SystemExit(f'The namespace starts with ip_unprivileged_port_start {PORT_START["value"]}; '
                         f'every group expects the entry {ctl["DNS_PORT"]} privileged')
    # A network namespace shares the host filesystem. Redirect every controller
    # file path to a private temporary directory, and reject unexpected disk
    # writes and commands even if a called helper changes in a future revision.
    with tempfile.TemporaryDirectory(prefix='xq-proxy-netns-test-') as directory:
        base = Path(directory)
        scope = ctl['guard_text'].__globals__
        paths = {
            'STATE': base / 'state',
            'STATEFILE': base / 'state' / 'state.json',
            'ENABLED': base / 'state' / 'enabled',
            'RESOLV': base / 'etc' / 'resolv.conf',
            'CONF': base / 'etc' / 'sing-box.json',
            'WSL_RESOLV': base / 'wsl' / 'resolv.conf',
            'RUNTIME': base / 'run' / 'xq-proxy-enabled',
            'LOCK_DIR': base / 'run' / 'xq-proxyctl',
        }
        for path in paths.values():
            path.parent.mkdir(parents=True, exist_ok=True)
        paths['STATE'].mkdir(exist_ok=True)
        paths['WSL_RESOLV'].write_text('nameserver ' + WSL_DNS + '\n')
        paths['RESOLV'].symlink_to(paths['WSL_RESOLV'])
        scope.update(paths)
        original_atomic, original_run = scope['atomic'], scope['run']
        events = []

        def test_atomic(path, *args, **kwargs):
            if not Path(path).resolve().is_relative_to(base):
                raise AssertionError('Controller attempted a write outside test directory: ' + str(path))
            return original_atomic(path, *args, **kwargs)

        # Every command by the absolute path the controller names it with: none by a bare name.
        def test_run(args, **kwargs):
            if args[0] == scope['SYSTEMCTL']:
                return simulated_systemctl(args)
            if args[0] not in (scope['NFT'], scope['CONNTRACK'], scope['IP'], scope['SS']):
                raise AssertionError('Unexpected controller command in network-only test: ' + repr(args))
            return original_run(args, **kwargs)

        def test_event(message, priority=syslog.LOG_INFO):
            events.append((priority, message))     # never into the host's journal

        scope.update(atomic=test_atomic, run=test_run, event=test_event)
        assert (scope['NFT'], scope['CONNTRACK'], scope['IP']) == (NFT, CONNTRACK, IP)
        lifecycle(ctl, scope, events, full)
        core_connections(ctl)
        forwarding(ctl)
        dns_entry_packets(ctl, full)
        entry_ownership(ctl, scope, full)
        mapping_cleanup(ctl)
        block_only_leftover(ctl)
        privileged_entry(ctl, full)
        entry_migration(ctl, scope, events, full)
        if full:
            exercise(ctl)
        else:
            print('SKIPPED (rootless, uid 0 is the only UID): the five DNS groups that need the core '
                  'and applications as different real UIDs; run them with sudo unshare --net', flush=True)


class Tun:
    """A TUN device as the core holds it: it exists while the descriptor is open."""

    def __init__(self, *, address=None, up=False, ipv6=True):
        self.fd = os.open('/dev/net/tun', os.O_RDWR)
        fcntl.ioctl(self.fd, TUNSETIFF, struct.pack('16sH22x', b'xq-tun', IFF_TUN_NO_PI))
        if not ipv6:
            set_sysctl('ipv6/conf/xq-tun/disable_ipv6', '1')
        if address:
            run([IP, 'address', 'add', address, 'dev', 'xq-tun'])
        if up:
            run([IP, 'link', 'set', 'xq-tun', 'up'])

    def drain(self):
        while select.select([self.fd], [], [], 0)[0]:
            os.read(self.fd, 65535)

    def inject(self, packet):
        """A packet that arrives through this TUN, as the core writes what comes back from the proxy."""
        os.write(self.fd, packet)

    def packets(self, timeout):
        """The IPv4 packets the kernel sends out through this TUN within timeout."""
        found, deadline = [], time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            ready, _, _ = select.select([self.fd], [], [], left)
            if not ready:
                break
            packet = os.read(self.fd, 65535)
            if packet and packet[0] >> 4 == 4:
                found.append(packet)
        return found

    def close(self):
        if self.fd is None:
            return
        os.close(self.fd)
        self.fd = None
        # The kernel removes a TUN that is not persistent with its last descriptor.
        for _ in range(100):
            if subprocess.run([IP, 'link', 'show', 'xq-tun'], capture_output=True).returncode:
                return
            time.sleep(0.02)
        raise RuntimeError('TUN xq-tun outlived its descriptor')


def udp_to(packet, address, port):
    header = (packet[0] & 0x0f) * 4
    return (packet[9] == socket.IPPROTO_UDP and packet[16:20] == socket.inet_aton(address)
            and int.from_bytes(packet[header + 2:header + 4], 'big') == port)


def udp_packet(source, sport, destination, dport, payload):
    """An IPv4 UDP datagram as a peer sends it, without a UDP checksum (which IPv4 allows)."""
    udp = struct.pack('!HHHH', sport, dport, 8 + len(payload), 0) + payload
    header = struct.pack('!BBHHHBBH4s4s', 0x45, 0, 20 + len(udp), 0, 0x4000, 64, socket.IPPROTO_UDP, 0,
                         socket.inet_aton(source), socket.inet_aton(destination))
    total = sum(struct.unpack('!10H', header))
    while total >> 16:
        total = (total & 0xffff) + (total >> 16)
    return header[:10] + struct.pack('!H', ~total & 0xffff) + header[12:] + udp


def sysctl(name):
    return Path('/proc/sys/net', name).read_text().strip()


def set_sysctl(name, value):
    Path('/proc/sys/net', name).write_text(value + '\n')


def route_get(destination, *, uid=None, family='-4', oif=None):
    """The kernel's own output route lookup: (0, route) or (exit code, ip's message). With oif,
    as for a socket tied to that device (SO_BINDTODEVICE, IP_UNICAST_IF, IP_PKTINFO)."""
    args = ([IP, '-j', family, 'route', 'get', destination] + ([] if uid is None else ['uid', str(uid)])
            + ([] if oif is None else ['oif', oif]))
    r = subprocess.run(args, capture_output=True, text=True, timeout=15)
    return (0, json.loads(r.stdout)[0]) if r.returncode == 0 else (r.returncode, r.stderr.strip())


def route_errno(destination, *, uid):
    """The errno of the kernel's own IPv4 output route lookup for uid (0 for a route), asked over
    rtnetlink as ip does: ip's words for it depend on its version and the locale."""
    attributes = (struct.pack('=HH4s', 8, RTA_DST, socket.inet_aton(destination))
                  + struct.pack('=HHI', 8, RTA_UID, uid))
    # struct rtmsg: family, dst_len, src_len, tos, table, protocol, scope, type, flags.
    body = struct.pack('=BBBBBBBBI', socket.AF_INET, 32, 0, 0, 0, 0, 0, 0, 0) + attributes
    with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE) as s:
        s.settimeout(4)
        s.send(struct.pack('=IHHII', 16 + len(body), RTM_GETROUTE, NLM_F_REQUEST, 1, 0) + body)
        reply = s.recv(65536)
    _, kind = struct.unpack_from('=IH', reply)
    # NLMSG_ERROR carries the negative errno right after the header; a route comes as RTM_NEWROUTE.
    return -struct.unpack_from('=i', reply, 16)[0] if kind == NLMSG_ERROR else 0


def route_get_input(destination, *, source, iif):
    """The kernel's input route lookup for a packet arriving on iif, reverse-path check included."""
    r = subprocess.run([IP, '-j', 'route', 'get', destination, 'from', source, 'iif', iif],
                       capture_output=True, text=True, timeout=15)
    return (0, json.loads(r.stdout)[0]) if r.returncode == 0 else (r.returncode, r.stderr.strip())


def ours(family):
    """The rules at the reserved priorities and the routes of table 20260, as ip lists them."""
    rules = [r for r in json.loads(run([IP, '-j', family, 'rule', 'show']))
             if r.get('priority') in (18400, 18401, 18402)]
    routes = [r for r in json.loads(run([IP, '-N', '-j', family, 'route', 'show', 'table', 'all']))
              if str(r.get('table')) == '20260']
    return rules, routes


def routing():
    return ours('-4'), ours('-6')


def attached(rules):
    """Rules as ip lists them while the TUN exists: without it, ip marks the iif rule detached."""
    return [{key: value for key, value in rule.items() if key != 'iif_detached'} for rule in rules]


def chains():
    data = json.loads(run([NFT, '-j', 'list', 'table', 'inet', TABLE]))
    return {item['chain']['name'] for item in data['nftables'] if 'chain' in item}


def refused(call, said, context):
    try:
        call()
    except RuntimeError as exc:
        assert str(exc) == said, f'{context}: {exc}'
    else:
        raise AssertionError(context + ': not refused')


def started(script, uid, port, *args):
    """A helper of uid that binds port (the entry, as the core or as an intruder) and says it is ready."""
    with entry_bindable(uid, port):
        process = subprocess.Popen([sys.executable, '-I', '-u', '-c', script, str(uid), str(port), *map(str, args)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert read_line(process) == {'ready': True}
    return process


def stopped(processes):
    for process in processes:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=3)


def load_guard(text):
    """A guard text as it stands, a variant included, in place of whatever table is loaded."""
    exists = subprocess.run([NFT, 'list', 'table', 'inet', TABLE], capture_output=True).returncode == 0
    run([NFT, '-f', '-'], data=('delete table inet xq_proxy\n' if exists else '') + text)


def variant(text, old, new):
    """text with old, which occurs exactly once, replaced: a guard as it was, or with one protection out."""
    assert text.count(old) == 1, (old, text.count(old))
    return text.replace(old, new)


def without(text, fragment, count=1):
    """text without its lines that contain fragment, of which there are exactly count."""
    lines = text.splitlines(True)
    kept = [line for line in lines if fragment not in line]
    assert len(lines) - len(kept) == count, (fragment, len(lines) - len(kept))
    return ''.join(kept)


def hits(chain, fragment):
    """The packet counter of the one rule of chain whose listing by nft contains fragment."""
    lines = [line for line in run([NFT, 'list', 'chain', 'inet', TABLE, chain]).splitlines() if fragment in line]
    assert len(lines) == 1, (chain, fragment, lines)
    return int(re.search(r'counter packets (\d+)', lines[0]).group(1))


def ct_marks(*selector):
    """The marks of the IPv4 flows conntrack lists for selector (it prints them in decimal)."""
    listed = run([CONNTRACK, '-L', '-f', 'ipv4', *selector])
    return [int(part[5:]) for line in listed.splitlines() for part in line.split() if part.startswith('mark=')]


def last_ack():
    """TCP sockets that closed and still wait for the other side's last ACK."""
    return run(['ss', '-H', '-t', '-n', 'state', 'last-ack']).splitlines()


def listed_as(process, address, uid):
    """How the controller names the UDP and TCP socket a test process holds on the entry port."""
    name = Path(f'/proc/{process.pid}/comm').read_text().strip()
    return [f'{netid} {address} 由 {name}（pid {process.pid}）以 uid {uid} 监听' for netid in ('udp', 'tcp')]


def forget(*selectors):
    """Delete the IPv4 flows of each conntrack selector (exit 1 when there were none)."""
    for selector in selectors:
        subprocess.run([CONNTRACK, '-D', '-f', 'ipv4', *selector], capture_output=True, timeout=15)


def fresh():
    """The namespace as main() found it: lo alone, no ruleset, no rule or route of this feature, no
    flow in its DNS zone or with either of its marks."""
    assert [item['ifname'] for item in json.loads(run([IP, '-j', 'link', 'show']))] == ['lo']
    assert run([NFT, 'list', 'ruleset']) == '' and routing() == (([], []), ([], []))
    addresses = json.loads(run([IP, '-j', '-4', 'address', 'show', 'dev', 'lo']))
    assert [a['local'] for link in addresses for a in link['addr_info']] == ['127.0.0.1'], addresses
    for selector in (('--zone', '20262'), ('--mark', '0x2000000/0x2000000'), ('--mark', '0x4000000/0x4000000')):
        assert run([CONNTRACK, '-L', '-f', 'ipv4', *selector]) == '', selector
    assert sysctl('ipv4/ip_unprivileged_port_start') == PORT_START['value']


def lifecycle(ctl, scope, events, full):
    """Routing and guard lifecycle against the real kernel: rules, the resident blackhole,
    the attach wait on a real TUN, TUN loss, attach refusals, OFF route removal, the
    reverse-path check, and a refused repair ON. Leaves the namespace fresh again."""
    route_core = CORE_UID if full else 0
    app = APP_UID          # rootless it is unmapped: outside every uidrange, like any application UID
    state = {'uid': route_core, 'host': HOST, 'interface': 'test-wan', 'port': 4066}
    run([IP, 'link', 'set', 'lo', 'up'])
    run([IP, 'address', 'add', WSL_DNS + '/32', 'dev', 'lo'])
    run([IP, 'link', 'add', 'test-wan', 'type', 'dummy'])
    run([IP, 'link', 'set', 'test-wan', 'up'])
    run([IP, 'address', 'add', '198.18.0.2/24', 'dev', 'test-wan'])
    run([IP, 'route', 'add', 'default', 'via', HOST, 'dev', 'test-wan'])
    run([IP, '-6', 'address', 'add', '2001:db8:1::2/64', 'dev', 'test-wan', 'nodad'])
    run([IP, '-6', 'route', 'add', 'default', 'dev', 'test-wan'])
    rp_before = {name: sysctl(f'ipv4/conf/{name}/rp_filter') for name in ('all', 'test-wan')}
    tuns, children = [], []
    try:
        # Without this feature an application's IPv4 and IPv6 leave through the physical interface.
        assert route_get(PUBLIC, uid=app)[1]['dev'] == 'test-wan'
        assert route_get(PUBLIC6, uid=app, family='-6')[1]['dev'] == 'test-wan'
        scope['ENABLED'].write_text('on\n')
        ctl['install_guard'](state)
        ctl['save'](state)
        ctl['install_routes'](state)
        (rules4, routes4), (rules6, routes6) = routing()
        assert [(r['priority'], r.get('iif'), r.get('uid_start'), r['table']) for r in rules4] == [
            (18400, 'xq-tun', None, 'main'), (18401, None, route_core, 'main'), (18402, None, None, '20260')], rules4
        assert [(r['priority'], r['table']) for r in rules6] == [(18402, '20260')], rules6
        assert [(r.get('type'), r['dst'], r.get('metric')) for r in routes4] == [('6', 'default', 32760)], routes4
        assert [(r.get('type'), r['dst'], r.get('metric')) for r in routes6] == [('7', 'default', 1024)], routes6
        # Before any TUN: an application's IPv4 ends in the blackhole (EINVAL), not in the main table.
        assert route_errno(PUBLIC, uid=app) == errno.EINVAL, route_errno(PUBLIC, uid=app)
        assert route_get(PUBLIC, uid=route_core)[1]['dev'] == 'test-wan'
        # Not for a socket tied to the physical interface: a lookup with an output interface whose
        # route fails is taken as on-link there, gateway or none. Only the guard's socket-owner
        # reject stops what such a socket sends.
        code, got = route_get(PUBLIC, uid=app, oif='test-wan')
        assert code == 0 and got['dev'] == 'test-wan' and 'gateway' not in got, (code, got)
        # Control: without the blackhole the same lookup falls through to main, by its gateway.
        run([IP, 'route', 'del', 'blackhole', 'default', 'metric', '32760', 'table', '20260'])
        code, got = route_get(PUBLIC, uid=app, oif='test-wan')
        assert code == 0 and (got['dev'], got.get('gateway')) == ('test-wan', HOST), (code, got)
        assert route_errno(PUBLIC, uid=app) == 0
        ctl['install_routes'](state)
        assert route_errno(PUBLIC, uid=app) == errno.EINVAL
        for local in (WSL_DNS, '127.0.0.1', '198.18.0.2'):
            got = route_get(local, uid=app)[1]
            assert (got.get('type'), got['dev']) == ('local', 'lo'), (local, got)
        for uid in (app, route_core):
            code, message = route_get(PUBLIC6, uid=uid, family='-6')
            assert code and 'test-wan' not in message, (uid, message)
        assert ctl['route_issues'](state) == ['IPv4 默认路由未正确指向 TUN'], ctl['route_issues'](state)
        print('PASS: rules and the resident blackhole go in without a TUN: an application UID\'s IPv4 that no '
              'socket ties to a device ends in the blackhole (EINVAL), never the main table; tied to the physical '
              'interface, the kernel takes it as on-link there (without the blackhole: by the main table\'s '
              'gateway), so only the guard\'s socket-owner reject stops it; the core keeps main; loopback, own '
              'addresses and 10.255.255.254 stay local; IPv6 is unreachable for every UID', flush=True)

        # The core creates its TUN, gives it its address and only then sets it up; attach waits.
        before = routing()
        disable_before = {name: sysctl(f'ipv6/conf/{name}/disable_ipv6') for name in ('all', 'default', 'lo', 'test-wan')}
        timeline, failure = {}, []

        def core_starts():
            try:
                time.sleep(0.2)
                tuns.append(Tun())
                time.sleep(0.3)
                run([IP, 'address', 'add', '172.30.255.1/30', 'dev', 'xq-tun'])
                time.sleep(0.3)
                timeline['ipv6_before_up'] = sysctl('ipv6/conf/xq-tun/disable_ipv6')
                timeline['routes_before_up'] = ours('-4')[1]
                run([IP, 'link', 'set', 'xq-tun', 'up'])
                timeline['up'] = time.monotonic()
            except Exception as exc:
                failure.append(exc)

        thread = threading.Thread(target=core_starts)
        thread.start()
        try:
            ctl['attach_routes'](state)
            attached_at = time.monotonic()
        finally:
            thread.join()
        if failure:
            raise failure[0]
        assert attached_at >= timeline['up'], 'attach routed before the TUN was up'
        assert not [r for r in timeline['routes_before_up'] if r.get('dev') == 'xq-tun'], timeline
        assert timeline['ipv6_before_up'] == '1', 'IPv6 was still on when the TUN came up'
        (rules4, routes4), six = routing()
        assert (attached(rules4), six) == (attached(before[0][0]), before[1]), 'attach changed a rule or an IPv6 route'
        tun_routes = [r for r in routes4 if r not in before[0][1]]
        assert [(r.get('type'), r['dst'], r.get('dev'), r.get('metric')) for r in tun_routes] == [
            (None, 'default', 'xq-tun', None)], tun_routes
        assert all(r in routes4 for r in before[0][1]), 'attach removed a route'
        addresses = json.loads(run([IP, '-j', '-6', 'address', 'show', 'dev', 'xq-tun']))
        assert not [a for link in addresses for a in link.get('addr_info', [])], addresses
        assert {name: sysctl(f'ipv6/conf/{name}/disable_ipv6') for name in disable_before} == disable_before
        assert route_get(PUBLIC, uid=app)[1]['dev'] == 'xq-tun'
        assert route_get(PUBLIC, uid=route_core)[1]['dev'] == 'test-wan'
        assert ctl['route_issues'](state) == [] and ctl['tun_ipv6_issue']() is None
        print('PASS: attach waits for a real TUN with exactly 172.30.255.1/30 that is up, turns IPv6 off on that '
              'TUN alone before it is up, and adds only the TUN route', flush=True)

        # The core goes: the kernel takes the TUN route with the TUN, the blackhole stays.
        tuns.pop().close()
        rules4, routes4 = ours('-4')
        assert [r.get('iif_detached', 'attached') for r in rules4 if r['priority'] == 18400] == [None], rules4
        assert [(r.get('type'), r.get('metric')) for r in routes4] == [('6', 32760)], routes4
        assert route_errno(PUBLIC, uid=app) == errno.EINVAL
        assert route_get(PUBLIC, uid=route_core)[1]['dev'] == 'test-wan'
        assert ctl['route_issues'](state) == ['IPv4 默认路由未正确指向 TUN'], ctl['route_issues'](state)
        tuns.append(Tun(address='172.30.255.1/30', up=True))
        ctl['attach_routes'](state)
        assert route_get(PUBLIC, uid=app)[1]['dev'] == 'xq-tun' and ctl['route_issues'](state) == []
        print('PASS: TUN loss leaves the blackhole and every rule: an application UID\'s IPv4 that no socket ties '
              'to a device fails closed in routing itself; status names only the TUN route, which attach restores '
              'for the next TUN', flush=True)

        # A restarted core's new TUN, before its route: attach gives it none over a guard not on record.
        tuns.pop().close()
        tuns.append(Tun(address='172.30.255.1/30', up=True))
        held = routing()
        for label, damage, said in (
                ('nft flush chain', [NFT, 'flush', 'chain', 'inet', TABLE, 'output'],
                 '已加载的防直连规则与记录不一致；拒绝附加路由。请执行 xq_proxyon 重新加载'),
                ('nft flush ruleset', [NFT, 'flush', 'ruleset'],
                 '防直连规则表 inet xq_proxy 不存在（可能被 nft flush ruleset 清空）；拒绝附加路由。请执行 xq_proxyon 重建')):
            ctl['install_guard'](state)
            run(damage)
            refused(lambda: ctl['attach_routes'](state), said, 'attach after ' + label)
            assert routing() == held, 'a refused attach changed routing after ' + label
            assert route_errno(PUBLIC, uid=app) == errno.EINVAL
        ctl['install_guard'](state, dns_active=False)
        refused(lambda: ctl['attach_routes'](state),
                ctl['PENDING'] + '防直连规则停在只阻断形态；拒绝附加路由。请执行 xq_proxyon 继续', 'attach while blocking')
        assert routing() == held
        ctl['install_guard'](state)
        ctl['attach_routes'](state)
        assert route_get(PUBLIC, uid=app)[1]['dev'] == 'xq-tun'
        print('PASS: attach refuses a flushed chain, a deleted table and the block-only guard, and gives no '
              'route to the new TUN; the recorded full guard gets it', flush=True)

        # Reverse-path filtering, against the kernel's own input lookup of Karing's reply.
        if route_core == 0:
            # uid 0, the only UID here, is the routing core, so rule 18401 covers the reverse-path
            # lookup the kernel makes as uid 0. On the host uid 0 is an application UID; so it is here
            # without that rule.
            run([IP, 'rule', 'del', 'pref', '18401', 'uidrange', '0-0', 'lookup', 'main'])
        strict = 'test-wan 的反向路径过滤为严格模式（rp_filter=1），会丢弃 Karing 的回包'
        tun_before = sysctl('ipv4/conf/xq-tun/rp_filter')
        try:
            for every, wan, accepted in (('0', '1', False), ('1', '0', False), ('0', '2', True),
                                         ('2', '1', True), ('0', '0', True)):
                set_sysctl('ipv4/conf/all/rp_filter', every)
                set_sysctl('ipv4/conf/test-wan/rp_filter', wan)
                code, got = route_get_input('198.18.0.2', source=HOST, iif='test-wan')
                assert (code == 0) == accepted, (every, wan, got)
                assert ctl['rp_filter_issue']('test-wan') == (None if accepted else strict), (every, wan)
                assert (sysctl('ipv4/conf/all/rp_filter'), sysctl('ipv4/conf/test-wan/rp_filter')) == (every, wan)
            # Strict on the TUN passes: the reverse path of what comes in through it is the TUN.
            set_sysctl('ipv4/conf/all/rp_filter', '0')
            set_sysctl('ipv4/conf/xq-tun/rp_filter', '1')
            assert route_get_input('172.30.255.1', source=PUBLIC, iif='xq-tun')[0] == 0
            assert ctl['rp_filter_issue']('no-such-wan').startswith('无法读取 no-such-wan 的 rp_filter：')
        finally:
            set_sysctl('ipv4/conf/xq-tun/rp_filter', tun_before)
            for name, value in rp_before.items():
                set_sysctl(f'ipv4/conf/{name}/rp_filter', value)
            if route_core == 0:
                ctl['install_routes'](state)
        assert ctl['route_issues'](state) == []
        print('PASS: strict reverse-path filtering on the physical interface (all or its own, the larger counts) '
              'makes the kernel reject Karing\'s reply, loose and off pass it, strict on the TUN passes; status '
              'reports exactly the strict physical case and writes no rp_filter', flush=True)

        # OFF: exactly this feature's rules and routes go; someone else's at the same places stay.
        mine = routing()
        foreign = ([IP, 'rule', 'add', 'pref', '18402', 'from', '192.0.2.0/24', 'lookup', '20260'],
                   [IP, '-6', 'rule', 'add', 'pref', '18401', 'lookup', 'main'],
                   [IP, 'route', 'add', '192.0.2.0/24', 'dev', 'test-wan', 'table', '20260'],
                   [IP, 'route', 'add', 'blackhole', 'default', 'metric', '7', 'table', '20260'],
                   [IP, '-6', 'route', 'add', '2001:db8:5::/64', 'dev', 'test-wan', 'table', '20260'])
        for command in foreign:
            run(command)
        everything = routing()
        theirs = tuple(tuple([item for item in listed if item not in kept] for listed, kept in zip(both, mine_both))
                       for both, mine_both in zip(everything, mine))
        assert [len(part) for family in theirs for part in family] == [1, 2, 1, 1], theirs
        ctl['remove_routes'](state)
        assert routing() == theirs, routing()
        ctl['remove_routes'](state)
        assert routing() == theirs, 'a repeated removal changed routing'
        assert ctl['off_residue'](core=False, guard=False, s=state) == []
        for command in foreign:
            run([word if word != 'add' else 'del' for word in command])
        ctl['remove_routes'](state)
        assert routing() == (([], []), ([], []))
        # Someone else's rule ahead of ours at the same priority (only by hand: ON never adds ours
        # behind one). The kernel deletes the first rule a selector matches, and an iif the
        # selector does not name matches any.
        for theirs_rule, completes in (
                ([IP, 'rule', 'add', 'pref', '18402', 'from', '192.0.2.0/24', 'lookup', 'main'], True),
                ([IP, 'rule', 'add', 'pref', '18402', 'iif', 'test-wan', 'lookup', '20260'], False)):
            run(theirs_rule)
            run([IP, 'rule', 'add', 'pref', '18402', 'lookup', '20260'])
            listed = ours('-4')[0]
            assert [ctl['owned_rule'](r, state, '-4') for r in listed] == [False, True], listed
            if completes:
                ctl['remove_routes'](state)
            else:
                refused(lambda: ctl['remove_routes'](state),
                        '本功能的 -4 策略路由删除失败；guard 保留：优先级 18402 上排在本功能规则之前的另一条规则'
                        '也符合它的删除条件，删除会先删掉那一条；请先移走那条规则', 'removal behind a matching rule')
            assert ours('-4')[0] == (listed[:1] if completes else listed), ours('-4')[0]
            run([word if word != 'add' else 'del' for word in theirs_rule])
            ctl['remove_routes'](state)
            assert routing() == (([], []), ([], []))
        print('PASS: OFF route removal deletes exactly this feature\'s rules, TUN route, blackhole and IPv6 '
              'unreachable, keeps someone else\'s rules and routes at the same priorities and table (ahead of '
              'ours too: deleted past one its selector skips, kept with ours behind one it matches), and '
              'repeats without error', flush=True)
        tuns.pop().close()

        # A repair ON over a lost guard: the block-only guard first, and a refusal leaves it.
        guard_core = CORE_UID if full else NOBODY
        client = APP_UID if full else 0
        repair = {'uid': guard_core, 'host': HOST, 'interface': 'test-wan', 'port': 4066}
        children.append(echo(0, WSL_DNS, 53, 'original-wsl'))
        children.append(echo(0, '127.0.0.1', 18080, 'ordinary'))
        port = ctl['DNS_PORT']
        foreign_dns = echo(0, '127.0.0.1', port, 'foreign-dns')     # someone else's server on the DNS port
        children.append(foreign_dns)
        tun = Tun(address='172.30.255.1/30', up=True, ipv6=False)
        tuns.append(tun)
        said = (ctl['PENDING'] + f'DNS 端口 {port} 已被其他进程占用，拒绝启用：'
                + '；'.join(listed_as(foreign_dns, f'127.0.0.1:{port}', 0)) + '。' + ctl['BLOCKING']
                + '。处理好这一项之后请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭')
        for label, damage, condition in (('nft flush ruleset', [NFT, 'flush', 'ruleset'], 'missing'),
                                         ('nft flush chain', [NFT, 'flush', 'chain', 'inet', TABLE, 'output'], 'altered')):
            ctl['install_guard'](repair)
            repair['phase'] = 'active'
            ctl['save'](repair)
            run(damage)
            events.clear()
            refused(ctl['on'], said, 'repair ON after ' + label)
            saved = json.loads(scope['STATEFILE'].read_text())
            loaded = ctl['firewall_digest']()
            assert (saved['phase'], saved['dns_active'], saved['guard_digest']) == ('repairing', False, loaded), saved
            assert saved['guard_source'] == ctl['guard_source'](saved, False, loaded)
            assert 'dns_nat_output' not in chains() and 'dns_zone_output' in chains()
            assert events == [(syslog.LOG_WARNING, f'guard {condition} while ON: block-only guard loaded before the checks')]
            zone, output = reject_hits('dns_zone_output'), reject_hits()
            for tcp in (False, True):
                for address, target, source in ((WSL_DNS, 53, WSL_DNS), (WSL_DNS, 53, '-'),
                                                (PUBLIC_DNS, 53, '-'), ('127.0.0.1', port, '-')):
                    expect(probe(client, address, target, tcp=tcp, source=source), None,
                           f'new DNS after a refused repair ({label}): {address}:{target} tcp={tcp}')
            assert reject_hits('dns_zone_output') >= zone + 8, 'new DNS was not rejected by the block-only rules'
            for tcp in (False, True):
                expect(probe(client, '127.0.0.1', 18080, tcp=tcp), 'ordinary', 'non-DNS loopback')
            expect(probe(client, PUBLIC, 443, tcp=True, device='test-wan'), None, 'forced physical egress')
            assert reject_hits() > output, 'physical egress did not hit the guard'
            tun.drain()
            probe(client, PUBLIC, 9, device='xq-tun')
            assert [p for p in tun.packets(1) if udp_to(p, PUBLIC, 9)], 'IPv4 did not reach the TUN'
            # Refused again: nothing changes, and nothing is claimed.
            listing, record = run([NFT, '--stateless', 'list', 'table', 'inet', TABLE]), scope['STATEFILE'].read_bytes()
            refused(ctl['on'], said, 'repeated repair ON after ' + label)
            assert run([NFT, '--stateless', 'list', 'table', 'inet', TABLE]) == listing
            assert scope['STATEFILE'].read_bytes() == record and len(events) == 1
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                result = ctl['status']()
            text = out.getvalue()
            assert result == 1 and '代理状态：ON，但配置异常' in text, text
            assert ('检查异常：' + ctl['PENDING'] + ctl['BLOCKING'] + '。请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭'
                    in text), text
            assert 'DNS 接管：暂停（防直连规则停在只阻断形态，新 DNS 被拒绝，不是直连）' in text, text
        print('PASS: a repair ON over a flushed ruleset or chain loads the block-only guard before the checks that '
              'refuse; after the refusal new DNS is rejected (not direct), loopback works, physical egress is '
              'rejected and IPv4 still reaches the TUN; refused again nothing changes; status says so', flush=True)
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=3)
        for tun in tuns:
            tun.close()
    run([NFT, 'delete', 'table', 'inet', TABLE])
    for path in (scope['ENABLED'], scope['STATEFILE']):
        path.unlink(missing_ok=True)
    run([IP, 'link', 'delete', 'test-wan'])
    run([IP, 'address', 'del', WSL_DNS + '/32', 'dev', 'lo'])
    assert [item['ifname'] for item in json.loads(run([IP, '-j', 'link', 'show']))] == ['lo']
    assert routing() == (([], []), ([], [])) and run([NFT, 'list', 'ruleset']) == ''
    assert {name: sysctl(f'ipv4/conf/{name}/rp_filter') for name in ('all',)} == {'all': rp_before['all']}


class Karing:
    """The Karing stand-in at HOST:4066 behind the veth pair test-wan, in a network namespace of its own."""

    def __init__(self):
        self.process = subprocess.Popen([sys.executable, '-I', '-u', '-c', KARING], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert read_line(self.process) == {'unshared': True}
        run([IP, 'link', 'add', 'test-wan', 'type', 'veth', 'peer', 'name', 'karing0'])
        run([IP, 'link', 'set', 'karing0', 'netns', str(self.process.pid)])
        # No IPv6 on it: the kernel's own neighbour discovery would count among the rejects.
        set_sysctl('ipv6/conf/test-wan/disable_ipv6', '1')
        run([IP, 'address', 'add', US + '/24', 'dev', 'test-wan'])
        run([IP, 'link', 'set', 'test-wan', 'up'])
        self.process.stdin.write('go\n')
        self.process.stdin.flush()
        assert read_line(self.process) == {'ready': True}

    def send(self, **command):
        self.process.stdin.write(json.dumps(command) + '\n')
        self.process.stdin.flush()

    def result(self):
        return read_line(self.process, timeout=8)

    def close(self):
        run([IP, 'link', 'delete', 'test-wan'], check=False)
        stopped([self.process])


def wan_socket(kind, port=0):
    """A socket of this process bound to test-wan, as the core binds its own to the physical interface."""
    s = socket.socket(socket.AF_INET, kind)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b'test-wan\0')
    if kind == socket.SOCK_DGRAM:
        s.bind((US, port))
    return s


class Lan:
    """A host of a LAN behind this WSL at LAN_HOST, in a network namespace of its own behind test-lan."""

    def __init__(self):
        self.process = subprocess.Popen([sys.executable, '-I', '-u', '-c', LAN], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert read_line(self.process) == {'unshared': True}
        run([IP, 'link', 'add', 'test-lan', 'type', 'veth', 'peer', 'name', 'lan0'])
        run([IP, 'link', 'set', 'lan0', 'netns', str(self.process.pid)])
        set_sysctl('ipv6/conf/test-lan/disable_ipv6', '1')
        run([IP, 'address', 'add', '192.0.2.1/24', 'dev', 'test-lan'])
        run([IP, 'link', 'set', 'test-lan', 'up'])
        self.process.stdin.write('go\n')
        self.process.stdin.flush()
        assert read_line(self.process) == {'ready': True}

    def ask(self, **command):
        self.process.stdin.write(json.dumps(command) + '\n')
        self.process.stdin.flush()
        return read_line(self.process, timeout=8)

    def close(self):
        run([IP, 'link', 'delete', 'test-lan'], check=False)
        stopped([self.process])


def forwarding(ctl):
    """The guard's forward chain against the real kernel, for a LAN host behind this WSL that it
    routes: into the TUN only; out of it only what belongs to a flow that went in; nothing else,
    Karing on the physical interface included, and nothing new from the TUN to the LAN. Controls:
    without the final reject and with policy accept, the LAN reaches Karing; without the state
    test, a new flow from the TUN reaches the LAN. Mode-independent: no socket of a UID is involved.
    Routes are the main table's alone (the TUN for 203.0.113.0/24, Karing's subnet on test-wan),
    so that only the forward chain decides."""
    state = {'uid': 0, 'host': HOST, 'interface': 'test-wan', 'port': 4066}
    run([IP, 'link', 'set', 'lo', 'up'])
    before = sysctl('ipv4/ip_forward')
    karing = lan = tun = None
    try:
        set_sysctl('ipv4/ip_forward', '1')
        karing, lan = Karing(), Lan()
        tun = Tun(address='172.30.255.1/30', up=True, ipv6=False)
        run([IP, 'route', 'add', '203.0.113.0/24', 'dev', 'xq-tun'])

        def lan_to_karing():
            """What Karing gets of a datagram the LAN host sends it through this WSL."""
            karing.send(op='udp', timeout=1)
            assert karing.result() == {'ready': True}
            lan.ask(op='send', to=HOST, port=4066)
            return karing.result()['got']

        def tun_to_lan():
            """What the LAN host's listener gets of a new datagram that comes in through the TUN."""
            tun.inject(udp_packet(PUBLIC, 7777, LAN_HOST, 5300, b'new'))
            return lan.ask(op='listen', timeout=1)['got']

        # Without the guard this namespace forwards as any router does: the probes see it.
        assert lan_to_karing() == 'lan', 'control: the LAN host did not reach Karing without the guard'
        assert tun_to_lan() == 'new', 'control: a new datagram from the TUN did not reach the LAN without the guard'
        guard = ctl['guard_text'](state)
        load_guard(guard)
        # The chain's one reject is its last rule.
        rejects = reject_hits('forward')
        assert lan_to_karing() is None, 'the LAN host reached Karing'
        assert reject_hits('forward') > rejects, 'the LAN host\'s datagram to Karing did not reach the final reject'
        # Into the TUN, and back for that flow.
        tun.drain()
        sport = lan.ask(op='send', to=PUBLIC, port=9)['sport']
        assert [p for p in tun.packets(1) if udp_to(p, PUBLIC, 9)], 'the LAN host\'s datagram did not reach the TUN'
        tun.inject(udp_packet(PUBLIC, 9, LAN_HOST, sport, b'reply'))
        assert lan.ask(op='reply', timeout=1)['got'] == 'reply', 'the answer through the TUN did not reach the LAN'
        rejects = reject_hits('forward')
        assert tun_to_lan() is None, 'a new flow from the TUN reached the LAN'
        assert reject_hits('forward') > rejects, 'the new flow from the TUN did not reach the final reject'
        print('PASS: forwarded IPv4 of a LAN host goes into the TUN, and back to it only as part of that flow; to '
              'Karing on the physical interface, and from the TUN as a new flow, it is rejected', flush=True)
        # Controls: each protection out.
        load_guard(variant(variant(guard, 'type filter hook forward priority -10; policy drop;',
                                   'type filter hook forward priority -10; policy accept;'),
                           'ct state established,related counter accept\n        counter reject with icmpx type '
                           'admin-prohibited\n', 'ct state established,related counter accept\n'))
        assert lan_to_karing() == 'lan', 'control: policy accept without the final reject did not let the LAN through'
        load_guard(variant(guard, 'iifname "xq-tun" ct state established,related counter accept',
                           'iifname "xq-tun" counter accept'))
        assert tun_to_lan() == 'new', 'control: without the state test a new flow from the TUN did not get through'
        print('PASS: controls: with policy accept and no final reject the LAN host reaches Karing; without the state '
              'test a new flow from the TUN reaches the LAN', flush=True)
    finally:
        for part in (lan, karing):
            if part is not None:
                part.close()
        if tun is not None:
            tun.close()
        set_sysctl('ipv4/ip_forward', before)
        run([NFT, 'delete', 'table', 'inet', TABLE], check=False)
        forget(('-s', LAN_HOST), ('-d', LAN_HOST), ('-s', PUBLIC), ('-d', PUBLIC))
    fresh()


def core_connections(ctl):
    """What the kernel sends for a connection the core began once the core's socket is closed: the
    ACK of a closed socket (TIME_WAIT, orphan), an orphan's last data and FIN, an ICMP error for a
    late datagram. Karing gets all of it. No application socket gets through on the core mark, a
    flow Karing began never counts as the core's even with the mark, and the core answering on such
    a flow does not mark it. Controls: the guard without the mark rules reproduces the rejected
    last ACK (Karing stuck in LAST_ACK, retransmitting its FIN); each protection taken out lets
    its packet through. Mode-independent: uid 0 is the core, then (guard reloaded for an unmapped
    core UID) an application."""
    core = {'uid': 0, 'host': HOST, 'interface': 'test-wan', 'port': 4066}
    app = dict(core, uid=NOBODY)
    bit = ctl['CORE_MARK']
    written = f'ct mark & {bit:#x} != 0'            # as guard_text writes it
    listed = f'ct mark & {bit:#010x} != 0x00000000'     # as nft lists it
    run([IP, 'link', 'set', 'lo', 'up'])
    ratelimit = sysctl('ipv4/icmp_ratelimit')
    karing = None
    try:
        set_sysctl('ipv4/icmp_ratelimit', '0')    # no ICMP error of ours is held back by its rate limit
        karing = Karing()

        def tcp_close(read_after, close_after, payload=False):
            karing.send(op='tcp', read_after=read_after, close_after=close_after)
            s = wan_socket(socket.SOCK_STREAM)
            s.connect((HOST, 4066))
            sent = owed = 0
            if payload:
                s.setblocking(False)
                with contextlib.suppress(BlockingIOError):
                    while True:
                        sent += s.send(b'x' * 65536)
                owed = struct.unpack('i', fcntl.ioctl(s.fileno(), SIOCOUTQNSD, b'\0' * 4))[0]
            s.close()
            return karing.result(), sent, owed

        def datagram(port=0):
            """A datagram of this process to Karing from port; its port, and whether Karing got it."""
            karing.send(op='udp', timeout=1)
            assert karing.result() == {'ready': True}
            s = wan_socket(socket.SOCK_DGRAM, port)
            with contextlib.suppress(OSError):     # a rejected send fails with EPERM
                s.sendto(b'sent', (HOST, 4066))
            port = s.getsockname()[1]
            s.close()
            return port, karing.result()['got'] == 'sent'

        def late(port):
            """A datagram from Karing to port of ours, where no socket is: did our ICMP error reach it?"""
            karing.send(op='udp', timeout=1, port=port)
            return karing.result()['refused']

        load_guard(ctl['guard_text'](core))     # every counter starts at 0
        seen, _, _ = tcp_close(0, 0.3)
        assert seen == {'state': 7, 'retransmits': 0, 'received': 0}, seen
        seen, sent, owed = tcp_close(0.3, 0, payload=True)
        assert owed > 0 and seen == {'state': 7, 'retransmits': 0, 'received': sent}, (seen, sent, owed)
        assert reject_hits() == 0, 'a packet of a closed core socket was rejected'
        assert hits('output', f'{listed} tcp dport 4066') > 0, 'no packet took the core-mark TCP rule'
        print('PASS: a core TCP connection that the core closes first ends without a reject: Karing reaches '
              'CLOSED with no retransmission, and data the closed socket still owed arrives in full '
              f'({sent} bytes, {owed} unsent at close); the closed socket\'s packets take the core-mark rule',
              flush=True)

        port, got = datagram()
        assert got and ct_marks('-p', 'udp', '--sport', str(port), '--dport', '4066') == [bit], ct_marks(
            '-p', 'udp', '--sport', str(port), '--dport', '4066')
        assert late(port), 'our ICMP error for a closed core UDP socket did not reach Karing'
        assert hits('output', f'{listed} meta l4proto icmp ct state related') > 0
        # A flow Karing began: not the core's, even with the mark on its record.
        run([CONNTRACK, '-I', '-p', 'udp', '-s', HOST, '-d', US, '--sport', '4066', '--dport', '40999',
             '--mark', f'{bit:#x}', '-t', '30'])
        rejects = reject_hits()
        assert not late(40999) and reject_hits() > rejects, 'an ICMP error on a flow Karing began got through'
        # The core answering on a flow Karing began does not mark it.
        assert not late(40998)
        datagram(40998)
        assert ct_marks('-p', 'udp', '-s', HOST, '--sport', '4066', '--dport', '40998') == [0], \
            'the core answering on a flow Karing began marked it'
        # An application on the port of the core's closed UDP socket: that flow carries the mark.
        load_guard(ctl['guard_text'](app))
        rejects = reject_hits()
        _, got = datagram(port)
        assert not got and reject_hits() > rejects, 'an application sent on a core-marked flow'
        assert ct_marks('-p', 'udp', '--sport', str(port), '--dport', '4066') == [bit]
        print('PASS: the ICMP error for a late datagram to a closed core UDP socket reaches Karing; on a flow '
              'Karing began it is rejected even with the core mark on the record, and the core answering on '
              'such a flow does not mark it; an application socket bound to the physical interface on a '
              'core-marked flow is rejected', flush=True)

        def past_karing():
            """The errno (0: none) of a datagram of the core to ELSEWHERE:9999 and of its TCP connection to
            ELSEWHERE:4066, both from sockets bound to test-wan as the core's own are."""
            got = []
            for kind, port in ((socket.SOCK_DGRAM, 9999), (socket.SOCK_STREAM, 4066)):
                s = wan_socket(kind)
                s.settimeout(2)
                try:
                    if kind == socket.SOCK_DGRAM:
                        s.sendto(b'past', (ELSEWHERE, port))
                    else:
                        s.connect((ELSEWHERE, port))
                    got.append(0)
                except OSError as exc:
                    got.append(exc.errno)
                finally:
                    s.close()
            return tuple(got)

        # The core's sockets reach Karing alone: another address of its host is refused by the
        # final reject, by UDP (the send fails, EPERM) and by TCP (its ICMP error, EHOSTUNREACH).
        load_guard(ctl['guard_text'](core))
        final = last_rule_hits()
        assert past_karing() == (errno.EPERM, errno.EHOSTUNREACH), past_karing()
        assert last_rule_hits() >= final + 2, 'the core\'s packets past Karing did not reach the final reject'
        # Controls: each rule that lets the core's packets out, without its destination test, lets
        # the same probe through to that address (refused there by its kernel, or sent).
        by_mark = f'ct direction original {written}'
        for rule, through in (
                (f'meta skuid 0 ip daddr {HOST} tcp dport 4066 counter accept', (errno.EPERM, errno.ECONNREFUSED)),
                (f'meta skuid 0 ip daddr {HOST} meta l4proto udp counter accept', (0, errno.EHOSTUNREACH)),
                (f'oifname "test-wan" ip daddr {HOST} {by_mark} tcp dport 4066 counter accept',
                 (errno.EPERM, errno.ECONNREFUSED)),
                (f'oifname "test-wan" ip daddr {HOST} {by_mark} meta l4proto udp counter accept',
                 (0, errno.EHOSTUNREACH))):
            load_guard(variant(ctl['guard_text'](core), rule, rule.replace(f'ip daddr {HOST} ', '')))
            assert past_karing() == through, (rule, past_karing())
        print('PASS: the core\'s sockets bound to the physical interface reach Karing alone: UDP to another address '
              'of its host fails with EPERM and TCP to its port 4066 there with EHOSTUNREACH, both at the final '
              'reject; controls: without the destination test of either core accept rule or either core-mark rule '
              'the same probe gets through', flush=True)

        # Controls: each protection out, the same packets.
        load_guard(without(ctl['guard_text'](core), written, 3))
        rejects = reject_hits()
        seen, _, _ = tcp_close(0, 0.3)
        assert seen['state'] == 9 and seen['retransmits'] > 0, seen
        assert reject_hits() > rejects
        load_guard(ctl['guard_text'](core))
        marked, _ = datagram()
        load_guard(without(ctl['guard_text'](app), f'meta skuid != {NOBODY} counter reject'))
        assert datagram(marked)[1], 'control: an application on a marked flow, without the socket reject'
        load_guard(variant(ctl['guard_text'](core), f'ct direction original {written} meta l4proto icmp',
                           f'{written} meta l4proto icmp'))
        run([CONNTRACK, '-I', '-p', 'udp', '-s', HOST, '-d', US, '--sport', '4066', '--dport', '40997',
             '--mark', f'{bit:#x}', '-t', '30'])
        assert late(40997), 'control: an ICMP error on a marked flow Karing began, without the direction test'
        print('PASS: controls: without the core-mark rules Karing stays in LAST_ACK retransmitting its FIN and '
              'the last ACK is rejected (the bug); without the socket reject before them an application gets '
              'through on a marked flow; without the direction test a marked flow Karing began does', flush=True)
    finally:
        if karing is not None:
            karing.close()
        set_sysctl('ipv4/icmp_ratelimit', ratelimit)
        run([NFT, 'delete', 'table', 'inet', TABLE], check=False)
        forget(('-s', HOST), ('-d', HOST), ('-s', ELSEWHERE), ('-d', ELSEWHERE))
    fresh()


def dns_entry_packets(ctl, full):
    """TCP DNS through the entry, closed either way round, against the real kernel: the closing
    packets the kernel sends for a closed socket (the client's last ACK from TIME_WAIT, the
    entry's) find their mapping, and neither side is left in LAST_ACK. Control: with port 53
    classified only from a socket, as before, the client's last ACK is rejected and the entry
    stays in LAST_ACK. Then the entry's answers count only from the core's sockets, and with no
    listener the kernel's own RST and ICMP error still end a query at once."""
    core = CORE_UID if full else NOBODY
    client, server, other = (APP_UID, CORE_UID, OTHER_UID) if full else (0, 0, 0)
    state = {'uid': core, 'host': HOST, 'interface': 'test-wan', 'port': 4066}
    port = ctl['DNS_PORT']
    guard = ctl['guard_text'](state)
    # Rootless the entry has uid 0, like every test process, not the core UID on record.
    served = guard if full else without(guard, f'th sport {port} meta skuid != {core} counter drop')
    run([IP, 'link', 'set', 'lo', 'up'])
    run([IP, 'address', 'add', WSL_DNS + '/32', 'dev', 'lo'])
    children = []
    try:
        entry = started(ENTRY, server, port)
        children.append(entry)

        def query(first):
            entry.stdin.write(first + '\n')
            entry.stdin.flush()
            answer = json.loads(run([sys.executable, '-I', '-c', CLIENT, str(client), first]))
            assert answer == {'reply': 'answer:query'}, answer
            assert read_line(entry) == {'served': first}
            time.sleep(0.5)
            return last_ack()

        load_guard(served)
        for first in ('client', 'server'):
            rejects = reject_hits()
            lingering = query(first)
            assert lingering == [] and reject_hits() == rejects, (first, lingering, reject_hits() - rejects)
        print('PASS: TCP DNS to 10.255.255.254:53 closed by the client first (its last ACK from TIME_WAIT has '
              'no socket) and by the entry first: no reject, nobody left in LAST_ACK', flush=True)

        load_guard(variant(served, f'meta skuid {core} return\n        meta nfproto ipv4',
                           f'meta skuid != {core} meta nfproto ipv4'))
        rejects = reject_hits()
        lingering = query('client')
        assert [line for line in lingering if f'127.0.0.1:{port} ' in line] and reject_hits() > rejects, lingering
        # With the fix loaded, the ACK to the entry's next retransmitted FIN reaches it.
        load_guard(served)
        deadline = time.monotonic() + 5
        while last_ack() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert last_ack() == [], last_ack()
        print('PASS: control: classified only from a socket, as before, the client\'s last ACK is rejected and '
              'the entry stays in LAST_ACK; once the fix is loaded its retransmitted FIN is answered', flush=True)
        stopped(children)

        load_guard(guard)
        drops = hits('dns_zone_output', 'drop')
        children.append(echo(other, '127.0.0.1', port, 'foreign-dns'))
        for tcp in (False, True):
            expect(probe(client, WSL_DNS, tcp=tcp), None, f'an answer from another UID\'s socket tcp={tcp}')
        assert hits('dns_zone_output', 'drop') > drops, 'answers of another UID were not dropped'
        stopped(children)
        for tcp in (False, True):
            result = probe(client, WSL_DNS, tcp=tcp)
            assert (result['reply'], result.get('error')) == (None, 'ConnectionRefusedError'), result
        print('PASS: answers from the entry port count only from the core UID\'s sockets (another UID\'s '
              'listener there is dropped); with no listener the kernel\'s RST and ICMP error refuse a TCP and a '
              'UDP query at once', flush=True)
    finally:
        stopped(children)
        run([NFT, 'delete', 'table', 'inet', TABLE], check=False)
        run([IP, 'address', 'del', WSL_DNS + '/32', 'dev', 'lo'], check=False)
        forget(('--zone', '20262'))
    fresh()


def entry_ownership(ctl, scope, full):
    """dns_entry() against what ss lists for real sockets (without -p) and what /proc shows of who
    holds them: the entry is the core's only from its MainPID with the core UID on record; anything
    else on the port is named by the processes that hold it, or as unseen when none does.
    check_dns_port() refuses ON over it, attach() refuses before any route, status reports it."""
    core, other = (CORE_UID, OTHER_UID) if full else (0, 0)
    state = {'uid': core, 'host': HOST, 'interface': 'test-wan', 'port': 4066, 'phase': 'active'}
    port = ctl['DNS_PORT']
    run([IP, 'link', 'set', 'lo', 'up'])
    children = []
    try:
        entry = echo(core, '127.0.0.1', port, 'core')
        children.append(entry)
        SYSTEMD['main_pid'] = str(entry.pid)
        assert ctl['dns_entry'](state) == (True, []), ctl['dns_entry'](state)
        ctl['check_dns_port'](state)
        # The unit has no main process, or the core UID on record is another: not the core's sockets.
        for main, uid in (('0', core), (str(entry.pid), NOBODY)):
            SYSTEMD['main_pid'] = main
            got = ctl['dns_entry'](dict(state, uid=uid))
            assert got == (False, listed_as(entry, f'127.0.0.1:{port}', core)), (main, uid, got)
        SYSTEMD['main_pid'] = str(entry.pid)
        intruder = echo(other, '127.0.0.2', port, 'intruder')
        children.append(intruder)
        foreign = listed_as(intruder, f'127.0.0.2:{port}', other)
        assert ctl['dns_entry'](state) == (True, foreign), ctl['dns_entry'](state)
        refused(lambda: ctl['check_dns_port'](state), f'DNS 端口 {port} 已被其他进程占用，拒绝启用：' + '；'.join(foreign),
                'ON with another listener on the entry port')
        scope['ENABLED'].write_text('on\n')
        ctl['save'](state)
        before = routing(), run([NFT, 'list', 'ruleset'])
        refused(ctl['attach'], ctl['entry_taken'](foreign) + '；guard 保留，拒绝附加路由',
                'attach with another listener on the entry port')
        assert (routing(), run([NFT, 'list', 'ruleset'])) == before, 'a refused attach changed the network'
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = ctl['status']()
        assert result == 1 and '检查异常：' + ctl['entry_taken'](foreign) in out.getvalue(), out.getvalue()
        # A socket on the port that no process holds (in flight in a message, its sender's copy closed):
        # ss lists it, nobody can be named, and it is not the core's whatever its UID.
        stopped([intruder])
        carrier, kept = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as unseen:
                unseen.bind(('127.0.0.3', port))
                socket.send_fds(carrier, [b'socket'], [unseen.fileno()])
            got = ctl['dns_entry'](state)
            assert got == (True, [f'udp 127.0.0.3:{port} 由看不到的进程以 uid 0 监听']), got
        finally:
            for descriptor in socket.recv_fds(kept, 16, 1)[1]:
                os.close(descriptor)
            carrier.close()
            kept.close()
        # The core down, an IPv6 dual-stack wildcard on the port is handed whatever comes there.
        stopped(children)
        children.append(started(DUAL_STACK, other, port))
        assert ctl['dns_entry'](state) == (False, listed_as(children[-1], f'*:{port}', other)), ctl['dns_entry'](state)
        print('PASS: the entry is the core\'s only from the MainPID with the core UID on record (not without a '
              'main process, not with another UID); another listener on the port (another address, an IPv6 '
              'dual-stack wildcard) is named by the process /proc shows holding it, a socket nobody holds as '
              'unseen; ON and attach refuse before any change, status reports it', flush=True)
    finally:
        SYSTEMD['main_pid'] = '0'
        stopped(children)
        for path in (scope['ENABLED'], scope['STATEFILE']):
            path.unlink(missing_ok=True)
    fresh()


def mapping_cleanup(ctl):
    """delete_dns_connections() against real conntrack: every mapping (zone and mark) goes, shown
    by listing again; a flow in the zone without the mark and the mark outside the zone stay. The
    zone check reads real conntrack output: a flow in the zone with neither mark nor entry, and not
    to port 53 by its original tuple, refuses ON; one with the core mark (printed in decimal) is the
    feature's own, and so are unmarked ones from or to either entry and one to port 53.
    delete_zone_leftovers() deletes those with conntrack's own words for them (by mark, by original
    tuple) and keeps what is someone else's, port 53 in its reply tuple alone included."""
    state = {'uid': NOBODY, 'host': HOST, 'interface': 'test-wan', 'port': 4066}
    owned = dict(state, dns_zone=ctl['DNS_ZONE'], dns_mark=ctl['DNS_MARK'])
    bit, dns = ctl['CORE_MARK'], ctl['DNS_MARK']
    # Someone else's in the zone (neither mark, neither entry, not to port 53); the DNS mark outside the
    # zone; the core mark in the zone, on a flow that nothing else would make the feature's own.
    decoys = [('-s', '192.0.2.7', '-d', '192.0.2.8', '--sport', '40001', '--dport', '6000', '--zone', '20262',
               '--mark', '0x1'),
              ('-s', '127.0.0.1', '-d', WSL_DNS, '--sport', '40002', '--dport', '53', '--mark', f'{dns:#x}'),
              ('-s', '192.0.2.7', '-d', '192.0.2.8', '--sport', '40003', '--dport', '6000', '--zone', '20262',
               '--mark', f'{bit:#x}')]
    run([IP, 'link', 'set', 'lo', 'up'])
    run([IP, 'address', 'add', WSL_DNS + '/32', 'dev', 'lo'])
    try:
        load_guard(ctl['guard_text'](state))
        # Keep all 20 sockets open until the mappings are listed: a closed socket's ephemeral port can
        # be drawn again by the next one, which would put two queries on one conntrack tuple.
        with contextlib.ExitStack() as held:
            for _ in range(20):
                s = held.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
                s.sendto(b'query', (WSL_DNS, 53))
            assert len(ctl['dns_mappings']()) == 20, ctl['dns_mappings']()
        for decoy in decoys[:2]:
            run([CONNTRACK, '-I', '-p', 'udp', *decoy, '-t', '60'])
        ctl['delete_dns_connections']()
        assert ctl['dns_mappings']() == []
        zone = run([CONNTRACK, '-L', '-f', 'ipv4', '--zone', '20262']).splitlines()
        marked = run([CONNTRACK, '-L', '-f', 'ipv4', '--mark', f'{dns:#x}/{dns:#x}']).splitlines()
        assert [' sport=40001 ' in line for line in zone] == [True], zone
        assert [' sport=40002 ' in line and 'zone=' not in line for line in marked] == [True], marked
        ctl['delete_dns_connections']()     # nothing of its own listed: nothing deleted, no error
        refused(lambda: ctl['check_dns_reservations'](owned),
                'DNS conntrack zone 20262 存在不属于本功能的连接，拒绝启用', 'zone check over a flow of someone else')
        run([CONNTRACK, '-D', '-f', 'ipv4', '--zone', '20262', '--mark', '0x1'])
        run([CONNTRACK, '-I', '-p', 'udp', *decoys[2], '-t', '60'])
        ctl['check_dns_reservations'](owned)
        print('PASS: OFF\'s DNS cleanup deletes every mapping (20) and shows by listing that none is '
              'left, keeping a flow in the zone without the DNS mark and the mark outside the zone; the zone '
              'check refuses a flow of someone else there and takes one with the core mark as its own', flush=True)
        # Unmarked, from the entry and from the old one (what the kernel sends for a closed socket, a
        # late answer of the old entry), to the entry, and TCP to port 53 by its original tuple (what
        # the block-only guard classifies and neither translates nor marks, see block_only_leftover()):
        # this feature's own, no refusal.
        run([NFT, 'delete', 'table', 'inet', TABLE])      # no guard: nothing enters the zone meanwhile
        own = [('-p', 'udp', '-s', '127.0.0.1', '-d', WSL_DNS, '--sport', str(ctl['DNS_PORT']), '--dport', '41000'),
               ('-p', 'udp', '-s', '127.0.0.1', '-d', WSL_DNS, '--sport', str(LEGACY_PORT), '--dport', '42000'),
               ('-p', 'udp', '-s', '127.0.0.1', '-d', '127.0.0.1', '--sport', '43000', '--dport', str(ctl['DNS_PORT'])),
               ('-p', 'tcp', '-s', '172.30.255.1', '-d', PUBLIC_DNS, '--sport', '44000', '--dport', '53',
                '--state', 'ESTABLISHED')]
        for flow in own:
            run([CONNTRACK, '-I', *flow, '--zone', '20262', '-t', '60'])
        ctl['check_dns_reservations'](owned)
        assert ctl['zone_conflict'](owned, ctl['zone_flows']()) is None
        # Someone else's: and one with port 53 only in its reply tuple (an answer's tuple as the original).
        theirs = [('-s', '192.0.2.7', '-d', '192.0.2.8', '--sport', '5000', '--dport', '6000'),
                  ('-s', '192.0.2.8', '-d', '192.0.2.7', '--sport', '53', '--dport', '5001')]
        for flow in theirs:
            run([CONNTRACK, '-I', '-p', 'udp', *flow, '--zone', '20262', '-t', '60'])
        refused(lambda: ctl['check_dns_reservations'](owned),
                'DNS conntrack zone 20262 存在不属于本功能的连接，拒绝启用', 'zone check beside a flow of someone else')
        ctl['delete_zone_leftovers']()
        left = run([CONNTRACK, '-L', '-f', 'ipv4', '--zone', '20262']).splitlines()
        assert sorted(ctl['flow_words'](line)[2][0]['sport'] for line in left) == ['5000', '53'], left
        assert ctl['zone_conflict'](owned, ctl['zone_flows']()) == ('DNS conntrack zone 20262 存在不属于本功能的连接', 2)
        print('PASS: unmarked flows of the zone from or to either entry, or to port 53 by their original tuple, are '
              'the feature\'s own (no refusal); delete_zone_leftovers() deletes them and the core-marked one by real '
              'conntrack selectors, shown by listing again, and keeps the flows of someone else (port 53 in the '
              'reply tuple alone among them), over which ON still refuses', flush=True)
    finally:
        run([NFT, 'delete', 'table', 'inet', TABLE], check=False)
        forget(*(('-p', 'udp', *decoy) for decoy in decoys), ('--zone', '20262'))
        run([IP, 'address', 'del', WSL_DNS + '/32', 'dev', 'lo'], check=False)
    fresh()


def tcp_fields(packet):
    """(sport, dport, seq, ack, flags) of an IPv4 TCP segment; None for any other packet."""
    if packet[0] >> 4 != 4 or packet[9] != socket.IPPROTO_TCP:
        return None
    sport, dport, seq, ack, _, flags = struct.unpack_from('!HHIIBB', packet, (packet[0] & 0x0f) * 4)
    return sport, dport, seq, ack, flags


def inet_checksum(data):
    data += b'\0' * (len(data) % 2)
    total = sum(struct.unpack(f'!{len(data) // 2}H', data))
    while total >> 16:
        total = (total & 0xffff) + (total >> 16)
    return ~total & 0xffff


def tcp_segment(source, sport, destination, dport, seq, ack, flags):
    """An IPv4 TCP segment without options or payload as a peer sends it, both checksums right
    (the kernel checks the TCP one of what a TUN hands it)."""
    header = struct.pack('!HHIIBBHHH', sport, dport, seq, ack, 5 << 4, flags, 65535, 0, 0)
    pseudo = (socket.inet_aton(source) + socket.inet_aton(destination)
              + struct.pack('!BBH', 0, socket.IPPROTO_TCP, len(header)))
    header = header[:16] + struct.pack('!H', inet_checksum(pseudo + header)) + header[18:]
    ip = struct.pack('!BBHHHBBH4s4s', 0x45, 0, 20 + len(header), 0, 0x4000, 64, socket.IPPROTO_TCP, 0,
                     socket.inet_aton(source), socket.inet_aton(destination))
    return ip[:10] + struct.pack('!H', inet_checksum(ip)) + ip[12:] + header


def block_only_leftover(ctl):
    """The one flow of the DNS zone that neither mark nor entry tells, made by the real kernel. Under
    the block-only guard (an ON repairing a lost guard, an entry move), the last ACK of a TCP query
    to port 53 whose socket has closed (an orphan: no socket UID) is classified into the zone by
    dns_zone_output's th dport 53 rule, neither translated nor marked, and let out through the TUN:
    an unmarked flow with neither entry in its tuples, which the controllers before this revision
    took for someone else's (ON refused over it until it expired). own_flow() takes it for this
    feature's by its original tuple: the zone check does not refuse over it, and
    delete_zone_leftovers() deletes it with conntrack's own words for that tuple, keeping a flow of
    someone else beside it. The client is the core UID on record (uid 0, both modes): its socket's
    packets leave unclassified, as an application's query, translated, does under the full guard
    until its mapping is deleted; the server behind the TUN is this test, writing to the TUN."""
    fin, syn, ack = 0x01, 0x02, 0x10
    state = {'uid': 0, 'host': HOST, 'interface': 'test-wan', 'port': 4066}
    owned = dict(state, dns_zone=ctl['DNS_ZONE'], dns_mark=ctl['DNS_MARK'])
    us = ctl['TUN_ADDRESS'].split('/')[0]
    run([IP, 'link', 'set', 'lo', 'up'])
    tun = client = None

    def sent(flags, timeout=2):
        """The first TCP segment with all of flags the kernel sends out through the TUN."""
        deadline = time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0 and select.select([tun.fd], [], [], left)[0]:
            fields = tcp_fields(os.read(tun.fd, 65535))
            if fields and fields[4] & flags == flags:
                return fields
        raise AssertionError(f'no TCP segment with flags {flags:#x} left through the TUN')

    try:
        tun = Tun(address=ctl['TUN_ADDRESS'], up=True, ipv6=False)
        run([IP, 'route', 'add', PUBLIC_DNS + '/32', 'dev', 'xq-tun'])
        load_guard(ctl['guard_text'](state, dns_active=False))
        client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        client.setblocking(False)
        client.connect_ex((PUBLIC_DNS, 53))
        port, _, first, _, _ = sent(syn)
        tun.inject(tcp_segment(PUBLIC_DNS, 53, us, port, 1000, first + 1, syn | ack))
        assert select.select([], [client], [], 2)[1] and not client.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
        client.close()      # an orphan from here on: what the kernel still sends for it has no socket UID
        client = None
        _, _, closing, _, _ = sent(fin | ack)
        tun.inject(tcp_segment(PUBLIC_DNS, 53, us, port, 1001, closing + 1, fin | ack))
        last = sent(ack)
        assert last == (port, 53, closing + 1, 1002, ack), last     # its last ACK, let out through the TUN
        zone = run([CONNTRACK, '-L', '-f', 'ipv4', '--zone', '20262']).splitlines()
        assert len(zone) == 1, zone
        protocol, mark, tuples = ctl['flow_words'](zone[0])
        # By its marks and entries alone, someone else's: neither mark, neither entry in either tuple.
        assert (protocol, mark) == ('tcp', 0), zone
        assert tuples[0] == {'src': us, 'dst': PUBLIC_DNS, 'sport': str(port), 'dport': '53'}, zone
        assert not {(t.get(a), t.get(p)) for t in tuples for a, p in (('src', 'sport'), ('dst', 'dport'))} \
            & ctl['ENTRIES'], zone
        assert ctl['own_flow'](zone[0]), zone
        assert ctl['zone_conflict'](owned, ctl['zone_flows']()) is None
        ctl['check_dns_reservations'](owned)
        # As OFF does once its guard is gone (a clean ON, before its first one): by its original tuple.
        run([NFT, 'delete', 'table', 'inet', TABLE])
        theirs = ('-s', '192.0.2.7', '-d', '192.0.2.8', '--sport', '5000', '--dport', '6000')
        run([CONNTRACK, '-I', '-p', 'udp', *theirs, '--zone', '20262', '-t', '60'])
        ctl['delete_zone_leftovers']()
        left = run([CONNTRACK, '-L', '-f', 'ipv4', '--zone', '20262']).splitlines()
        assert [' sport=5000 dport=6000 ' in line for line in left] == [True], left
        print('PASS: under the block-only guard an orphaned TCP query\'s last ACK to port 53 leaves through the TUN '
              'and the kernel keeps it in the DNS zone with neither mark nor entry; it is the feature\'s own by its '
              'original tuple (no refusal), and delete_zone_leftovers() deletes it by that tuple, keeping a flow of '
              'someone else', flush=True)
    finally:
        if client is not None:
            client.close()
        run([NFT, 'delete', 'table', 'inet', TABLE], check=False)
        if tun is not None:
            tun.close()
        forget(('--zone', '20262'), ('-d', PUBLIC_DNS), ('-s', PUBLIC_DNS))
    fresh()


def bind_entry(uid, port, *, strip=False):
    """What a process of uid gets binding 127.0.0.1:port by TCP and UDP. With strip, root's own
    CAP_NET_BIND_SERVICE is taken out of its bounding and inheritable sets, as for a process
    that never had it; a UID other than 0 has none anyway once it drops root."""
    args = [sys.executable, '-I', '-c', BIND, str(uid), str(port)]
    if strip:
        args = [SETPRIV, '--inh-caps=-net_bind_service', '--bounding-set=-net_bind_service', *args]
    return json.loads(run(args))


def privileged_entry(ctl, full):
    """The DNS entry is a port no process without CAP_NET_BIND_SERVICE can bind while the
    namespace's ip_unprivileged_port_start is above it, which endpoint_fault() reports
    otherwise; at the threshold itself, or below, any process can take it."""
    port = ctl['DNS_PORT']
    run([IP, 'link', 'set', 'lo', 'up'])
    denied = {'udp': 13, 'tcp': 13}         # EACCES
    bound = {'udp': 'bound', 'tcp': 'bound'}
    # Processes without the capability: root without it, and as root another UID.
    without = [(0, True)] + ([(OTHER_UID, False)] if full else [])
    try:
        assert int(PORT_START['value']) > port and ctl['endpoint_fault']() is None
        got = bind_entry(0, port)
        assert got == bound, f'uid 0 with its capability could not bind the entry: {got}'
        for uid, strip in without:
            assert bind_entry(uid, port, strip=strip) == denied, (uid, strip)
        # The old entry was never protected: anyone could take it.
        for uid, strip in without:
            assert bind_entry(uid, LEGACY_PORT, strip=strip) == bound, (uid, strip)
        for threshold, protected in ((str(port), False), ('0', False), (str(port + 1), True)):
            set_sysctl('ipv4/ip_unprivileged_port_start', threshold)
            for uid, strip in without:
                assert bind_entry(uid, port, strip=strip) == (denied if protected else bound), (threshold, uid, strip)
            fault = ctl['endpoint_fault']()
            assert fault == (None if protected else
                             f'net.ipv4.ip_unprivileged_port_start 为 {threshold}：普通用户可以绑定 DNS 入口 '
                             f'127.0.0.1:{port}，无法保证入口只属于代理核心；请把它恢复为大于 {port} 的值（内核默认 1024）'), fault
        print(f'PASS: the DNS entry 127.0.0.1:{port} cannot be bound by TCP or UDP without CAP_NET_BIND_SERVICE '
              f'(root without it{", uid " + str(OTHER_UID) if full else ""}), where the old entry {LEGACY_PORT} can; '
              f'with ip_unprivileged_port_start at {port} or 0 it can, and endpoint_fault() says so; at {port + 1} '
              'it cannot', flush=True)
    finally:
        set_sysctl('ipv4/ip_unprivileged_port_start', PORT_START['value'])
    fresh()


def entry_migration(ctl, scope, events, full):
    """A connected UDP socket's DNS mapping made by an older controller's guard leads to the old
    entry 127.0.0.1:1053, which any user can listen on. Loading the new guard over it still sends
    that socket's queries there (the control). leave_old_entry() loads the block-only guard,
    under which new DNS is rejected, and shows every mapping gone; the new full guard then sends
    the same socket to the new entry, and the old one hears nothing more. Rootless, as in the
    DNS entry group, the core UID on record is unmapped and the one rule that drops answers from
    other UIDs' sockets is taken out of each guard."""
    port = ctl['DNS_PORT']
    core = CORE_UID if full else NOBODY
    server, client = (CORE_UID, APP_UID) if full else (0, 0)
    state = {'uid': core, 'host': HOST, 'interface': 'test-wan', 'port': 4066}
    original = scope['guard_text']

    def guard_text(s, dns_active=True):
        text = original(s, dns_active)
        return text if full else without(text, f'th sport {port} meta skuid != {core} counter drop')

    def older(text):
        """The same guard as a controller before the move wrote it: its entry at 1053."""
        for word in ('sport {} ', 'dport {} ', '@th,240,16 {} ', '127.0.0.1:{}\n'):
            assert word.format(port) in text, word
            text = text.replace(word.format(port), word.format(LEGACY_PORT))
        return text

    def heard(timeout=0.5):
        """What the old entry received since it was last asked."""
        got = []
        while select.select([listener.stdout], [], [], timeout)[0]:
            got.append(read_line(listener)['got'])
            timeout = 0.2
        return got

    run([IP, 'link', 'set', 'lo', 'up'])
    run([IP, 'address', 'add', WSL_DNS + '/32', 'dev', 'lo'])
    children, persistent = [], None
    scope['guard_text'] = guard_text
    try:
        listener = started(OLD_ENTRY, server, LEGACY_PORT)
        children.extend([listener, echo(server, '127.0.0.1', port, 'new-entry')])
        old = older(guard_text(state))
        load_guard(old)
        persistent = PersistentProbe(client, WSL_DNS, WSL_DNS)
        expect(persistent.query(), 'old-entry', 'a mapping of the older guard')
        assert heard() == ['query']
        # Control: the new full guard loaded over the old mapping, without the move.
        load_guard(guard_text(state))
        persistent.query()
        assert heard() == ['query'], 'control: the new guard alone ended the old mapping'
        assert [line for line in ctl['dns_mappings']() if f' sport={LEGACY_PORT} ' in line]
        load_guard(old)
        expect(persistent.query(), 'old-entry', 'the older guard again')
        assert heard() == ['query']
        # As ON does it: recorded by the older controller (zone and mark, no entry), then moved.
        record = dict(state, dns_zone=ctl['DNS_ZONE'], dns_mark=ctl['DNS_MARK'], phase='active')
        assert ctl['entry_moved'](record) and ctl['recorded_entry'](record) == LEGACY_PORT
        events.clear()
        ctl['leave_old_entry'](record, LEGACY_PORT)
        assert ctl['dns_mappings']() == [], ctl['dns_mappings']()
        assert 'dns_nat_output' not in chains() and (record['dns_active'], record['phase']) == (False, 'starting')
        assert events == [(syslog.LOG_INFO, f'DNS entry moves from 127.0.0.1:{LEGACY_PORT} to 127.0.0.1:{port}: '
                                            'block-only guard loaded, mappings to the old entry are deleted')], events
        expect(persistent.query(), None, 'new DNS under the block-only guard of the move')
        persistent.drain_rejection()
        ctl['install_guard'](record)
        assert record['dns_port'] == port and not ctl['entry_moved'](record)
        expect(persistent.query(), 'new-entry', 'the same socket after the move')
        assert heard() == [], 'the old entry still heard a query after the move'
        mappings = ctl['dns_mappings']()
        assert mappings and all(f' sport={port} ' in line for line in mappings), mappings
        print(f'PASS: a connected UDP socket\'s mapping to the old entry {LEGACY_PORT} still sends its queries '
              'there with the new guard loaded over it (control); leave_old_entry() rejects new DNS under the '
              f'block-only guard and shows every mapping gone, and the full guard then sends the same socket '
              f'to the entry {port}, the old one hearing nothing more', flush=True)
    finally:
        scope['guard_text'] = original
        if persistent is not None:
            persistent.close()
        stopped(children)
        run([NFT, 'delete', 'table', 'inet', TABLE], check=False)
        run([IP, 'address', 'del', WSL_DNS + '/32', 'dev', 'lo'], check=False)
        forget(('--zone', '20262'), ('--mark', f'{ctl["CORE_MARK"]:#x}/{ctl["CORE_MARK"]:#x}'),
               ('-s', '127.0.0.1', '-d', WSL_DNS), ('-s', WSL_DNS, '-d', WSL_DNS))
        scope['STATEFILE'].unlink(missing_ok=True)
    fresh()

def exercise(ctl):
    state = {'uid': CORE_UID, 'host': HOST, 'interface': 'test-wan', 'port': 4066}
    run([IP, 'link', 'set', 'lo', 'up'])
    run([IP, 'address', 'add', WSL_DNS + '/32', 'dev', 'lo'])
    for device in ('xq-tun', 'test-wan'):
        run([IP, 'link', 'add', device, 'type', 'dummy'])
        run([IP, 'link', 'set', device, 'up'])
    run([IP, 'address', 'add', '198.18.0.2/24', 'dev', 'test-wan'])
    run([IP, 'address', 'add', '172.30.255.1/30', 'dev', 'xq-tun'])
    run([IP, 'route', 'add', 'default', 'dev', 'test-wan'])
    run([IP, 'route', 'add', 'default', 'dev', 'xq-tun', 'table', '20260'])
    run([IP, 'rule', 'add', 'pref', '18400', 'iif', 'xq-tun', 'lookup', 'main'])
    run([IP, 'rule', 'add', 'pref', '18401', 'uidrange', f'{CORE_UID}-{CORE_UID}', 'lookup', 'main'])
    run([IP, 'rule', 'add', 'pref', '18402', 'lookup', '20260'])
    run([IP, '-6', 'route', 'add', 'unreachable', 'default', 'table', '20260'])
    run([IP, '-6', 'rule', 'add', 'pref', '18402', 'lookup', '20260'])
    assert json.loads(run([IP, '-j', 'route', 'get', WSL_DNS]))[0]['dev'] == 'lo'
    children = []
    persistent = None
    try:
        children.append(echo(0, WSL_DNS, 53, 'original-wsl'))
        children.append(echo(0, '127.0.0.53', 53, 'original-stub'))
        children.append(echo(0, '127.0.0.1', 18080, 'ordinary'))
        private = echo(CORE_UID, ctl['DNS_LISTEN'], ctl['DNS_PORT'], 'private')     # bound as the core's capability allows
        children.append(private)
        for active in (False, True):
            run([NFT, '--check', '-f', '-'], data=ctl['guard_text'](state, dns_active=active))
        ctl['install_guard'](state)

        # The original incident's source and destination are both 10.255.255.254.
        # Loopback stub and nonlocal DNS destinations exercise distinct reroutes.
        for uid in (0, APP_UID, OTHER_UID):
            for tcp in (False, True):
                for address, source in ((WSL_DNS, WSL_DNS),
                                        ('127.0.0.53', '127.0.0.2'),
                                        (PUBLIC_DNS, '-')):
                    result = probe(uid, address, tcp=tcp, source=source)
                    expect(result, 'private', f'DNS uid={uid} tcp={tcp} dst={address}')
                    assert result['peer'] == [address, 53], result
                expect(probe(uid, '127.0.0.1', 18080, tcp=tcp), 'ordinary', 'non-DNS loopback')
        print('PASS: TCP/UDP DNS works for all application UIDs, including exact WSL local tuple, loopback stub and public DNS; ordinary loopback unaffected', flush=True)

        for tcp in (False, True):
            expect(probe(0, WSL_DNS, tcp=tcp, source='127.0.0.2', sport=53),
                   'private', f'DNS reply to client port 53 tcp={tcp}')
            expect(probe(CORE_UID, WSL_DNS, tcp=tcp, source=WSL_DNS), None,
                   'core UID must not bypass guard or borrow application DNS')
        blocked_before = reject_hits()
        expect(probe(CORE_UID, '203.0.113.10', 443, tcp=True), None,
               'core UID arbitrary direct internet is blocked')
        assert reject_hits() > blocked_before, 'Core Internet probe did not hit the guard'
        # As the core's real UID: Karing's port elsewhere, and another port and address beside Karing,
        # each to the final reject (TCP by its ICMP error, UDP by the failed send).
        final = last_rule_hits()
        for address, port, tcp, code in ((PUBLIC, 4066, True, errno.EHOSTUNREACH), (PUBLIC, 9999, False, errno.EPERM),
                                         (ELSEWHERE, 9999, False, errno.EPERM)):
            result = probe(CORE_UID, address, port, tcp=tcp)
            assert (result['reply'], result.get('errno')) == (None, code), (address, port, tcp, result)
        assert last_rule_hits() >= final + 3, 'the core UID\'s probes past Karing did not reach the final reject'
        print('PASS: client source port 53 replies work; core UID has no unrestricted DNS/Internet bypass: '
              'Karing\'s port at another address and any other port or address beside Karing are rejected', flush=True)

        first = probe(APP_UID, WSL_DNS, source=WSL_DNS)
        expect(first, 'private', 'first application tuple')
        expect(probe(CORE_UID, WSL_DNS, source=WSL_DNS, sport=first['source'][1]),
               None, 'core must not inherit application NAT tuple')
        core_first = probe(CORE_UID, WSL_DNS, source=WSL_DNS)
        expect(core_first, None, 'first core tuple')
        expect(probe(APP_UID, WSL_DNS, source=WSL_DNS, sport=core_first['source'][1]),
               'private', 'application must not inherit untranslated core tuple')
        print('PASS: reused UDP source ports cannot transfer DNS mappings between the core and applications in either direction', flush=True)

        persistent = PersistentProbe(APP_UID, WSL_DNS, WSL_DNS)
        initial = persistent.query()
        expect(initial, 'private', 'persistent socket before OFF')
        ctl['install_guard'](state, dns_active=False)
        ctl['delete_dns_connections']()
        # No new NAT should be created while the guard-only shutdown stage runs.
        expect(persistent.query(), None, 'guard-only shutdown stage')
        persistent.drain_rejection()
        run([NFT, 'delete', 'table', 'inet', TABLE])
        after_off = persistent.query()
        expect(after_off, 'original-wsl', 'same socket after OFF')
        assert after_off['source'] == initial['source']
        ctl['install_guard'](state)
        after_on = persistent.query()
        expect(after_on, 'private', 'same socket after ON')
        assert after_on['source'] == initial['source']
        print('PASS: one connected UDP socket and source port survives ON -> guarded shutdown -> OFF -> ON with the correct DNS server each time', flush=True)

        # Losing the private listener must not fall back to the still-running
        # original WSL resolver. Losing TUN must not allow physical direct traffic.
        private.terminate()
        private.wait(timeout=3)
        ctl['delete_dns_connections']()
        for tcp in (False, True):
            expect(probe(APP_UID, WSL_DNS, tcp=tcp, source=WSL_DNS), None,
                   'private DNS service loss must fail closed')
        run([IP, 'link', 'delete', 'xq-tun'])
        blocked_before = reject_hits()
        expect(probe(0, '203.0.113.10', 443, tcp=True, device='test-wan'), None,
               'TUN loss must not allow forced physical egress')
        assert reject_hits() > blocked_before, 'Physical egress probe did not hit the guard'
        run([NFT, 'list', 'table', 'inet', TABLE])
        print('PASS: DNS listener/TUN loss preserves the independent fail-closed guard', flush=True)
    finally:
        if persistent is not None:
            persistent.close()
        for child in children:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=3)


if __name__ == '__main__':
    main()
