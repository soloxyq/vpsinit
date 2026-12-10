#!/usr/bin/python3 -I
"""Packet- and route-level regression tests in a fresh disposable network namespace.

Run: sudo unshare --net python3 -I tests/netns-check.py              (every group)
 or: unshare --user --map-root-user --net python3 -I tests/netns-check.py
     (rootless: every group but the one that needs the core and applications as
     different real UIDs at the same time)
The test refuses the host network, never touches resolv.conf, and never starts,
stops or resets a unit: systemctl is simulated (the core is inactive; its MainPID is 0
unless a group names a test listener as the core's main process; the loaded core unit
is this revision's, with prepare and attach as root) and any other systemctl call
fails the test. The only lifecycle methods called are on(), on its refusing paths, and
prepare() and attach(), as the core unit runs them. Every controller file path is
redirected to a private temporary directory (the core start record follows the
control lock's directory there; the core binary is a file of the test), and any
controller write outside it fails the test. main() of the controller, and with it its
host-namespace check, is never called. Sockets, devices, rules, routes and sysctls
exist only in the caller-created namespace and in network namespaces of its own
children (the Windows host, containers, the far end of a physical interface), each
reached by a veth pair. The only links are veth pairs, a bridge and the TUN, and none
is created unless the driver of each is built in or already loaded: loading a module
can create a device of its own in the initial namespace (the dummy module's dummy0).
It first prints the sha256 of the controller it loads and of itself.

Two topologies stand in for WSL's network. "Windows host outside LAN_V4"
(198.18.0.1/24, Karing behind test-wan) is kept for what matters only there: the
core-mark rules, which let out the socketless packets of the core's own flows to a
host the private-range accepts do not cover, and strict reverse-path filtering, which
drops Karing's replies there. The realistic one has the Windows host at
172.21.32.1/20 (Karing, and a second address 172.21.32.9) and this side at
172.21.40.2/20, as WSL's NAT network has them, with a LAN host 192.168.77.5 and a
public address 203.0.113.10 behind the Windows host: LAN destinations direct, DNS to
a private resolver taken over (by the guard; by routing with the guard gone),
connections the Windows host opens to a service here, a Docker-like bridge whose
containers this feature leaves alone, IPv6 on the physical interface, and an
application's source-routed datagrams, which a private first hop does not take past
the guard.

Rootless, uid 0 is the only UID of the user namespace. The DNS group that needs the
core and applications as different real UIDs at once is skipped; the routing groups
take uid 0 as the core and ask the kernel's route lookup for uid 23456 as an
application (unmapped there, so outside every uidrange, as any application UID is);
the guard group records an unmapped core UID, so that every test process is an
application. The core-connection group takes uid 0 as the core and then, with the
guard reloaded for an unmapped core UID, as an application, in both modes. The groups
of the realistic topology take uid 0 as an application (the guard of an unmapped core
UID, rule 18401 taken out) and as the core (the guard and rules for uid 0) in turn;
as root they run as the application and core UIDs under one guard and one set of
rules. The DNS entry group records an unmapped core UID rootless, and for its closing
tests alone takes out the one rule that drops answers from other UIDs' sockets (as
root it runs the guard as generated, the entry as the core UID); so do the other
groups whose entry stand-in answers an application rootless.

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
# The realistic topology: the Windows host (Karing) and this side of WSL's NAT network, another
# address on it, a LAN host and a second public address behind the Windows host.
WIN = '172.21.32.1'
WSL_IP = '172.21.40.2'
WIN_OTHER = '172.21.32.9'
LAN_HOST = '192.168.77.5'
PUBLIC_B = '203.0.113.11'
# IPv6 on the physical interface: the Windows host's link-local and ULA, this side's ULA.
WIN6 = 'fe80::1'
ULA_WIN, ULA_WSL = 'fd00:21::1', 'fd00:21::2'
# A Docker-like bridge, its address here, and two containers on it.
BRIDGE_NET, BRIDGE_IP, CT_A, CT_B = '172.17.0.0/16', '172.17.0.1', '172.17.0.2', '172.17.0.3'
# The priorities of this feature's rules, per family, as the design reserves them, and the private
# ranges its rules 18390 onwards keep in main, in their order.
RESERVED = {'-4': {18388, 18389, *range(18390, 18396), 18400, 18401, 18402},
            '-6': {18388, 18389, 18390, 18391, 18392, 18402}}
LAN_V4 = ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16', '224.0.0.0/4', '255.255.255.255/32')
LAN_V6 = ('fc00::/7', 'fe80::/10', 'ff00::/8')
# The kinds of link this test creates, by the module that drives each: veth pairs, a bridge and the
# TUN. One that is neither built in nor loaded would be loaded on first use.
LINK_DRIVERS = {'veth': 'veth', 'bridge': 'bridge', 'tun': 'tun'}
EXITS = 'xq_netns_check'        # the test's own table of where its packets leave this namespace
CONNTRACK = '/usr/sbin/conntrack'
SIOCOUTQNSD = 0x894B            # bytes a TCP socket has not sent yet
# The MainPID the simulated core unit reports, and the InvocationID of its last start.
SYSTEMD = {'main_pid': '0', 'invocation': ''}
# The capabilities the simulated core unit has, as systemctl show prints them.
CORE_CAPS = 'cap_net_bind_service cap_net_admin cap_net_raw'
# The core unit as systemd 255 shows it loaded (unit_fault()): this revision's capabilities, prepare
# and attach as root (+), and nothing newer on disk.
UNIT_PROPERTIES = ['--property=AmbientCapabilities', '--property=CapabilityBoundingSet',
                   '--property=NeedDaemonReload', '--property=ExecStartPreEx', '--property=ExecStartPostEx']
HOOK = ('{{ path=/usr/local/sbin/xq-proxyctl ; argv[]=/usr/local/sbin/xq-proxyctl {} ; flags=privileged ; '
        'start_time=[n/a] ; stop_time=[n/a] ; pid=0 ; code=(null) ; status=0/0 }}')
UNIT_SHOW = (f'AmbientCapabilities={CORE_CAPS}\nCapabilityBoundingSet={CORE_CAPS}\nNeedDaemonReload=no\n'
             f'ExecStartPreEx={HOOK.format("prepare")}\nExecStartPostEx={HOOK.format("attach")}\n')
BOOT_PROPERTIES = ['--property=LoadState', '--property=UnitFileState', '--property=FragmentPath',
                   '--property=DropInPaths', '--property=NeedDaemonReload']
BOOT_SHOW = ('LoadState=loaded\nUnitFileState=enabled\n'
             'FragmentPath=/etc/systemd/system/xq-proxy-boot.service\nDropInPaths=\nNeedDaemonReload=no\n')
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
RTA_DST, RTA_UID, RTA_IP_PROTO, RTA_DPORT = 1, 25, 27, 29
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
# An IPv6 destination may name its link (fe80::1%test-wan).
dest,_,scope=dest.partition('%')
family=socket.AF_INET6 if ':' in dest else socket.AF_INET
peer=(dest,int(port),0,socket.if_nametoindex(scope)) if scope else (dest,int(port))
s=socket.socket(family,socket.SOCK_STREAM if int(tcp) else socket.SOCK_DGRAM)
s.settimeout(0.7)
if device != '-': s.setsockopt(socket.SOL_SOCKET,socket.SO_BINDTODEVICE,device.encode()+b'\0')
if source != '-' or int(sport): s.bind((('::' if family==socket.AF_INET6 else '0.0.0.0') if source == '-' else source,int(sport)))
connected=False
def probe():
    global connected
    result={}
    try:
        if not connected: s.connect(peer); connected=True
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


# Karing's SOCKS port on a Windows host outside LAN_V4, in a network namespace of its own at the
# other end of test-wan: what the guard lets out arrives here, and this reports what arrived. The
# same host has a second address (ELSEWHERE) with nothing listening: what reaches it is refused by
# its kernel. Its way back to anyone else is this side. A TCP connection is read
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

# A host in a network namespace of its own at the other end of a veth pair (the Windows host, a
# container, the far end of a physical interface): first the ip commands of its setup there, then
# TCP and UDP listeners that answer with their label, the peer's address and what they were sent,
# and note each answer. A TCP client that sends 'client' closes first: the listener closes once it
# has. As a client itself it opens a TCP connection, says who closes it first and watches its own
# socket until it is closed (TCP_INFO state 7; 9 is LAST_ACK, still waiting for the other side's
# last ACK); sends a datagram; an ICMP echo; or a datagram too big for the path with DF set, for
# the path MTU its kernel learns from the ICMP error that answers it.
NODE = r'''
import json,os,socket,struct,subprocess,sys,threading,time
os.unshare(os.CLONE_NEWNET)
print(json.dumps({'unshared':True}),flush=True)
setup=json.loads(sys.stdin.readline())
for command in setup['ip']:
    subprocess.run(['/usr/sbin/ip',*command],check=True)
answered,lock=[],threading.Lock()
def answer(label,peer,data):
    with lock: answered.append(label)
    return f'{label}@{peer[0].partition("%")[0]}:'.encode()+data
def serve_udp(s,label):
    while True:
        data,peer=s.recvfrom(4096); s.sendto(answer(label,peer,data),peer)
def serve_tcp(s,label):
    while True:
        conn,peer=s.accept()
        with conn:
            conn.settimeout(3)
            try:
                data=conn.recv(4096); conn.sendall(answer(label,peer,data))
                if data==b'client':
                    while conn.recv(4096): pass
            except OSError: pass
for label,address,port in setup['listen']:
    family=socket.AF_INET6 if ':' in address else socket.AF_INET
    udp=socket.socket(family,socket.SOCK_DGRAM); tcp=socket.socket(family,socket.SOCK_STREAM)
    for s in (udp,tcp):
        if family==socket.AF_INET6: s.setsockopt(socket.IPPROTO_IPV6,socket.IPV6_V6ONLY,1)
        s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind((address,port))
    tcp.listen()
    threading.Thread(target=serve_udp,args=(udp,label),daemon=True).start()
    threading.Thread(target=serve_tcp,args=(tcp,label),daemon=True).start()
print(json.dumps({'ready':True}),flush=True)
def checksum(data):
    total=sum(struct.unpack(f'!{len(data)//2}H',data))
    while total>>16: total=(total&0xffff)+(total>>16)
    return ~total&0xffff
def tcp(command):
    s=socket.socket(socket.AF_INET6 if ':' in command['to'] else socket.AF_INET)
    s.settimeout(command.get('timeout',3))
    try:
        s.connect((command['to'],command['port'])); s.sendall(command['first'].encode()); reply=s.recv(4096).decode()
        if command['first']=='server':
            while s.recv(4096): pass
            s.shutdown(socket.SHUT_WR)
        else:
            s.shutdown(socket.SHUT_WR)
            while s.recv(4096): pass
    except OSError as exc:
        s.close()
        return {'reply':None,'errno':exc.errno}
    deadline=time.monotonic()+2
    while (info:=s.getsockopt(socket.IPPROTO_TCP,socket.TCP_INFO,104))[0]!=7 and time.monotonic()<deadline:
        time.sleep(0.02)
    s.close()
    return {'reply':reply,'state':info[0],'retransmits':struct.unpack_from('I',info,100)[0]}
def udp(command):
    s=socket.socket(socket.AF_INET6 if ':' in command['to'] else socket.AF_INET,socket.SOCK_DGRAM)
    s.settimeout(command.get('timeout',1))
    try:
        s.connect((command['to'],command['port'])); s.send(b'query')
        return {'reply':s.recv(4096).decode()}
    except OSError as exc:
        return {'reply':None,'errno':exc.errno}
    finally:
        s.close()
def ping(command):
    s=socket.socket(socket.AF_INET,socket.SOCK_RAW,socket.IPPROTO_ICMP); s.settimeout(1)
    ident=os.getpid()&0xffff
    body=struct.pack('!BBHHH',8,0,0,ident,1)+b'ping'
    s.sendto(body[:2]+struct.pack('!H',checksum(body))+body[4:],(command['to'],0))
    try:
        while True:
            data,peer=s.recvfrom(4096); header=(data[0]&15)*4
            if peer[0]==command['to'] and data[header]==0 and struct.unpack_from('!H',data,header+4)[0]==ident:
                return {'replied':True}
    except TimeoutError:
        return {'replied':False}
    finally:
        s.close()
def pmtu(command):
    # IP_MTU_DISCOVER, IP_PMTUDISC_DO, IP_MTU
    s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.setsockopt(socket.IPPROTO_IP,10,2)
    s.connect((command['to'],command['port'])); s.send(b'x'*command['size'])
    time.sleep(0.5)
    mtu=s.getsockopt(socket.IPPROTO_IP,14); s.close()
    return {'mtu':mtu}
for line in sys.stdin:
    command=json.loads(line)
    if command['op']=='answered':
        with lock: result={'answered':answered[:]}; answered.clear()
    else:
        result={'tcp':tcp,'udp':udp,'ping':ping,'pmtu':pmtu}[command['op']](command)
    print(json.dumps(result),flush=True)
'''

# A service of this WSL as an application runs it, TCP and UDP on address:port: each answer is its
# label, the peer's address and what it was sent. A TCP client says who closes first: 'server',
# and the service closes once it has answered; 'client', and it closes once the client has. Each
# TCP connection is reported once the service has closed it.
SERVICE = r'''
import json,os,socket,sys,threading
uid,port,address,label=sys.argv[1:]
if int(uid) != os.getuid(): os.setgroups([]); os.setgid(int(uid)); os.setuid(int(uid))
udp=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); udp.bind((address,int(port)))
tcp=socket.socket(); tcp.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
tcp.bind((address,int(port))); tcp.listen()
def udp_loop():
    while True:
        data,peer=udp.recvfrom(4096)
        udp.sendto(f'{label}@{peer[0]}:'.encode()+data,peer)
threading.Thread(target=udp_loop,daemon=True).start()
print(json.dumps({'ready':True}),flush=True)
while True:
    conn,peer=tcp.accept(); conn.settimeout(3)
    try:
        first=conn.recv(4096)
        conn.sendall(f'{label}@{peer[0]}:'.encode()+first)
        if first==b'client':
            while conn.recv(4096): pass
    except OSError as exc:
        first=type(exc).__name__.encode()
    conn.close()
    print(json.dumps({'served':first.decode()}),flush=True)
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

# A datagram of uid to dest:port, source-routed by hop: an IPv4 loose (lsrr) or strict (ssrr) source
# route option, or an IPv6 segment routing header (srh, type 4). The kernel routes it to hop, the first
# address of its route, and carries dest in the route; the result is its reply, or the error of its send.
SOURCE_ROUTED = r'''
import json,os,socket,struct,sys
uid,dest,port,hop,kind=sys.argv[1:]
if int(uid) != os.getuid(): os.setgroups([]); os.setgid(int(uid)); os.setuid(int(uid))
if kind=='srh':
    s=socket.socket(socket.AF_INET6,socket.SOCK_DGRAM)
    # Next header, length (two segments), type 4, segments left 1, last entry 1, flags, tag; then the
    # segments, the last of the path first: dest, then hop.
    srh=struct.pack('!BBBBBBH',0,4,4,1,1,0,0)+socket.inet_pton(socket.AF_INET6,dest)+socket.inet_pton(socket.AF_INET6,hop)
    s.setsockopt(socket.IPPROTO_IPV6,socket.IPV6_RTHDR,srh)
else:
    s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
    # Type, length 7, pointer 4 and the first hop, then the end of the options. The kernel may refuse
    # the option itself (stage "option"): 6.18 does without CAP_NET_RAW, whatever the firewall.
    try:
        s.setsockopt(socket.IPPROTO_IP,socket.IP_OPTIONS,bytes([{'lsrr':0x83,'ssrr':0x89}[kind],7,4])+socket.inet_aton(hop)+b'\0')
    except OSError as exc:
        print(json.dumps({'reply':None,'stage':'option','error':type(exc).__name__,'errno':exc.errno}))
        sys.exit(0)
s.settimeout(0.7)
result={'stage':'send'}
try:
    s.sendto(b'query',(dest,int(port)))
    result['reply']=s.recv(4096).decode()
except OSError as exc:
    result.update(reply=None,error=type(exc).__name__,errno=exc.errno)
print(json.dumps(result))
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


def neighbours(device, address):
    """The neighbour entries of address on device, whatever their state (INCOMPLETE, FAILED, ...)."""
    return json.loads(run([IP, '-j', 'neigh', 'show', 'dev', device, 'to', address]) or '[]')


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
    if args[1:] == ['show', '--property=ActiveState', '--property=SubState', 'xq-proxy.service']:
        active = 'active\nSubState=running\n' if SYSTEMD['main_pid'] != '0' else 'inactive\nSubState=dead\n'
        return subprocess.CompletedProcess(args, 0, 'ActiveState=' + active, '')
    if args[1:] == ['show', *BOOT_PROPERTIES, 'xq-proxy-boot.service']:
        return subprocess.CompletedProcess(args, 0, BOOT_SHOW, '')
    if args[1:] == ['show', '--property=MainPID', '--value', 'xq-proxy.service']:
        return subprocess.CompletedProcess(args, 0, SYSTEMD['main_pid'] + '\n', '')
    if args[1:] == ['show', '--property=InvocationID', '--value', 'xq-proxy.service']:
        return subprocess.CompletedProcess(args, 0, SYSTEMD['invocation'] + '\n', '')
    if args[1:] == ['show', *UNIT_PROPERTIES, 'xq-proxy.service']:
        return subprocess.CompletedProcess(args, 0, UNIT_SHOW, '')
    raise AssertionError('Unexpected systemctl call in network-only test: ' + repr(args))


def identify(full):
    """First of all, which controller this run tests and which revision of this test it is."""
    for label, path in (('controller', BASE / 'xq-proxyctl'), ('netns-check', Path(__file__).resolve())):
        print(f'{label}: {path} sha256 {hashlib.sha256(path.read_bytes()).hexdigest()}', flush=True)
    print('mode: ' + ('root (sudo unshare --net), every group' if full else
                      'rootless (unshare --user --map-root-user --net)'), flush=True)


def namespace_identity(path):
    """A namespace is its nsfs inode: two processes share one when their ns file has the same device
    and inode (2026-12-09, item 12: no longer the whole stat result)."""
    info = os.stat(path)
    return info.st_dev, info.st_ino


def main():
    full = initial_user_namespace()
    identify(full)
    if os.geteuid() != 0:
        raise SystemExit('Refusing to run without root in the namespace: ' + USAGE)
    # In a user namespace of its own this process can change no network namespace but
    # the ones that user namespace owns; the only-lo check below refuses any not fresh.
    if full and namespace_identity('/proc/self/ns/net') == namespace_identity('/proc/1/ns/net'):
        raise SystemExit('Refusing host network: ' + USAGE)
    interfaces = json.loads(run([IP, '-j', 'link', 'show']))
    if [item['ifname'] for item in interfaces] != ['lo']:
        raise SystemExit('Refusing a non-fresh namespace (expected only lo)')
    # Before the first link: no kind of link this test creates may load a module.
    link_preflight()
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
            # The control lock's directory, and with it the core start record (core_record_path()).
            'LOCK_DIR': base / 'run' / 'xq-proxyctl',
            # Only read here, for its digest (disk_identity()): never run.
            'CORE': base / 'bin' / 'sing-box',
        }
        for path in paths.values():
            path.parent.mkdir(parents=True, exist_ok=True)
        paths['STATE'].mkdir(exist_ok=True)
        paths['WSL_RESOLV'].write_text('nameserver ' + WSL_DNS + '\n')
        paths['RESOLV'].symlink_to(paths['WSL_RESOLV'])
        paths['CORE'].write_bytes(b'the core binary of the netns check\n')
        scope.update(paths)
        assert scope['core_record_path']() == paths['LOCK_DIR'] / 'core.json'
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
        # The simulated unit is the one this controller needs, and it reserves the design's priorities.
        assert scope['unit_fault']() is None, scope['unit_fault']()
        assert {family: set(found) for family, found in scope['RESERVED'].items()} == RESERVED, scope['RESERVED']
        assert (scope['LAN_V4'], scope['LAN_V6']) == (LAN_V4, LAN_V6), (scope['LAN_V4'], scope['LAN_V6'])
        lifecycle(ctl, scope, events, full)
        guard_listing(ctl, scope, full)
        check_verdicts(ctl, scope, full)
        foreign_tun_check(ctl)
        core_connections(ctl)
        dns_entry_packets(ctl, full)
        entry_ownership(ctl, scope, full)
        mapping_cleanup(ctl)
        block_only_leftover(ctl)
        privileged_entry(ctl, full)
        entry_migration(ctl, scope, events, full)
        lan_direct(ctl, scope, full)
        path_verification(ctl, scope, full)
        windows_initiated(ctl, scope, full)
        docker_bridge(ctl, scope, full)
        ipv6_lan(ctl, scope, full)
        source_route(ctl, scope, full)
        if full:
            exercise(ctl)
        else:
            print('SKIPPED (rootless, uid 0 is the only UID): the DNS group that needs the core and '
                  'applications as different real UIDs at once (exercise); run it with sudo unshare --net',
                  flush=True)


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

    def packets(self, timeout, version=4):
        """The IPv4 (or IPv6) packets the kernel sends out through this TUN within timeout."""
        found, deadline = [], time.monotonic() + timeout
        while (left := deadline - time.monotonic()) > 0:
            ready, _, _ = select.select([self.fd], [], [], left)
            if not ready:
                break
            packet = os.read(self.fd, 65535)
            if packet and packet[0] >> 4 == version:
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


def tcp_to(packet, address, port, flags=0x02):
    """An IPv4 TCP segment to address:port with flags (a SYN, by default)."""
    fields = tcp_fields(packet)
    return (fields is not None and packet[16:20] == socket.inet_aton(address) and fields[1] == port
            and fields[4] & flags == flags)


def link_preflight():
    """Refuse, before the first link, unless the driver of every kind of link this test creates
    is built in (modules.builtin) or loaded (/proc/modules): it would be loaded on first use, and
    loading a module can create a device of its own in the initial network namespace (dummy0)."""
    release = os.uname().release
    try:
        builtin = {Path(line.strip()).name.removesuffix('.ko').replace('-', '_') for line in
                   Path('/lib/modules', release, 'modules.builtin').read_text().splitlines() if line.strip()}
        loaded = {line.split()[0] for line in Path('/proc/modules').read_text().splitlines() if line.strip()}
    except OSError as exc:
        raise SystemExit(f'Refusing to create links: cannot tell which drivers are built in or loaded ({exc})')
    missing = [f'{kind} ({module})' for kind, module in LINK_DRIVERS.items() if module not in builtin | loaded]
    if missing:
        raise SystemExit('Refusing to create links whose driver is neither built in nor loaded: '
                         + ', '.join(missing) + '; loading it could create a device in the initial namespace')
    print('links: ' + ', '.join(f'{kind} ({"built in" if module in builtin else "loaded"})'
                                for kind, module in LINK_DRIVERS.items()), flush=True)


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


def route_get(destination, *, uid=None, family='-4', oif=None, extra=()):
    """The kernel's own output route lookup: (0, route) or (exit code, ip's message). With oif,
    as for a socket tied to that device (SO_BINDTODEVICE, IP_UNICAST_IF, IP_PKTINFO); extra are
    further words of ip route get (ipproto udp dport 53)."""
    args = ([IP, '-j', family, 'route', 'get', destination] + ([] if uid is None else ['uid', str(uid)])
            + ([] if oif is None else ['oif', oif]) + list(extra))
    r = subprocess.run(args, capture_output=True, text=True, timeout=15)
    return (0, json.loads(r.stdout)[0]) if r.returncode == 0 else (r.returncode, r.stderr.strip())


def route_errno(destination, *, uid, proto=None, dport=None):
    """The errno of the kernel's own IPv4 output route lookup for uid (0 for a route), asked over
    rtnetlink as ip does: ip's words for it depend on its version and the locale. With proto and
    dport, for that transport and destination port (the DNS rules select by them)."""
    attributes = (struct.pack('=HH4s', 8, RTA_DST, socket.inet_aton(destination))
                  + struct.pack('=HHI', 8, RTA_UID, uid))
    if proto is not None:
        attributes += (struct.pack('=HHB3x', 5, RTA_IP_PROTO, proto)
                       + struct.pack('=HH', 6, RTA_DPORT) + struct.pack('!H2x', dport))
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
             if r.get('priority') in RESERVED[family]]
    routes = [r for r in json.loads(run([IP, '-N', '-j', family, 'route', 'show', 'table', 'all']))
              if str(r.get('table')) == '20260']
    return rules, routes


def routing():
    return ours('-4'), ours('-6')


def kernel_rules(uid, *, detached):
    """This feature's rules as ip -N -j lists them (iproute2 6.1), for the core UID uid: main as 254,
    the transport by its number, the IPv6 DNS rules' unreachable action as 7, a host-length
    destination without its length, and rule 18400's device detached while there is no TUN."""
    def lan(priority, network):
        address, length = network.split('/')
        return {'priority': priority, 'src': 'all', 'dst': address,
                **({} if length in ('32', '128') else {'dstlen': int(length)}), 'iif': 'lo', 'table': '254'}

    def dns(priority, number, end):
        return {'priority': priority, 'src': 'all', 'iif': 'lo', 'ipproto': f'ipproto-{number}', 'dport': 53, **end}
    tun = {'priority': 18402, 'src': 'all', 'iif': 'lo', 'table': '20260'}
    return {'-4': [dns(18388, 17, {'table': '20260'}), dns(18389, 6, {'table': '20260'}),
                   *(lan(18390 + index, network) for index, network in enumerate(LAN_V4)),
                   {'priority': 18400, 'src': 'all', 'iif': 'xq-tun', **({'iif_detached': None} if detached else {}),
                    'table': '254'},
                   {'priority': 18401, 'src': 'all', 'uid_start': uid, 'uid_end': uid, 'table': '254'}, tun],
            '-6': [dns(18388, 17, {'action': '7'}), dns(18389, 6, {'action': '7'}),
                   *(lan(18390 + index, network) for index, network in enumerate(LAN_V6)), tun]}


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


def rule_hits(chain, rule):
    """The packet counter of the one rule of chain that nft lists as exactly rule, its counter's
    values left out: some rules of the guard are another one's end (ip daddr @lan_v4 counter accept)."""
    lines = [line for line in run([NFT, 'list', 'chain', 'inet', TABLE, chain]).splitlines()
             if re.sub(r'counter packets \d+ bytes \d+', 'counter', line.strip()) == rule]
    assert len(lines) == 1, (chain, rule, lines)
    return int(re.search(r'counter packets (\d+)', lines[0]).group(1))


def without_rule(text, rule):
    """text without its one line that is exactly rule, as guard_text writes it."""
    lines = text.splitlines(True)
    kept = [line for line in lines if line.strip() != rule]
    assert len(lines) - len(kept) == 1, (rule, len(lines) - len(kept))
    return ''.join(kept)


# The guard's output rules of the private ranges, and the core's socket reject, as nft lists them.
LAN_ACCEPT = 'meta skuid != {} ip daddr @lan_v4 counter accept'
LAN6_ACCEPT = 'meta skuid != {} ip6 daddr @lan_v6 counter accept'
CORE_REJECT = 'meta skuid {} counter reject with icmpx admin-prohibited'
SOCKETLESS_LAN = 'ip daddr @lan_v4 counter accept'
SOCKETLESS_LAN6 = 'ip6 daddr @lan_v6 counter accept'
TUN6_DROP = 'meta nfproto ipv6 oifname "xq-tun" counter drop'
DNS_REJECT = 'meta l4proto { tcp, udp } th dport 53 oifname != "xq-tun" counter reject with icmpx admin-prohibited'


def load_exits(postrouting, forward=()):
    """The test's own table of where packets leave this namespace: one named counter per (name,
    match), in postrouting, and in forward for what this namespace forwards, after every other
    chain. Only counts: both chains accept everything."""
    chains = ''.join(f'  chain {hook} {{\n    type filter hook {hook} priority 300; policy accept;\n'
                     + ''.join(f'    {match} counter name {name}\n' for name, match in counters) + '  }\n'
                     for hook, counters in (('postrouting', postrouting), ('forward', forward)) if counters)
    run([NFT, '-f', '-'], data=f'table inet {EXITS} {{\n' + ''.join(
        f'  counter {name} {{ }}\n' for name, _ in (*postrouting, *forward)) + chains + '}\n')


def counted(*names):
    """The packets each named counter of the test's own table has counted so far."""
    return tuple(json.loads(run([NFT, '-j', 'list', 'counter', 'inet', EXITS, name]))
                 ['nftables'][-1]['counter']['packets'] for name in names)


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
    """Routing and guard lifecycle against the real kernel, the Windows host outside LAN_V4: this
    feature's rules as the kernel lists them, each the controller's own; ON, ON again, OFF and a
    clean ON; the rule at 18402 of the controllers before 2026-11-28, refused by attach's own step
    and replaced by ON's, ours first (its commands recorded); the resident blackhole; DNS and the
    private ranges by routing; the attach wait on a real TUN, TUN loss, attach refusals; attach as
    the core unit runs it, with the core start record; OFF route removal; the reverse-path check;
    and a refused repair ON. Leaves the namespace fresh again."""
    route_core = CORE_UID if full else 0
    app = APP_UID          # rootless it is unmapped: outside every uidrange, like any application UID
    state = {'uid': route_core, 'host': HOST, 'interface': 'test-wan', 'port': 4066}
    run([IP, 'link', 'set', 'lo', 'up'])
    run([IP, 'address', 'add', WSL_DNS + '/32', 'dev', 'lo'])
    far = far_end('test-wan')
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
        # As the controller lists them (ip -N -j): each one its own and wanted, in the kernel's order.
        listed = {family: [r for r in ctl['rules'](family) if r.get('priority') in RESERVED[family]]
                  for family in ('-4', '-6')}
        assert listed == kernel_rules(route_core, detached=True), listed
        assert all(ctl['wanted_rule'](r, state, family) for family in listed for r in listed[family]), listed
        assert [(r.get('type'), r['dst'], r.get('metric')) for r in routes4] == [('6', 'default', 32760)], routes4
        assert [(r.get('type'), r['dst'], r.get('metric')) for r in routes6] == [('7', 'default', 1024)], routes6
        # ON again changes nothing; OFF leaves nothing of this feature; the next ON, a first one, puts
        # back the same.
        held = routing()
        ctl['install_routes'](state)
        assert routing() == held, 'a repeated ON changed routing'
        ctl['remove_routes'](state)
        assert routing() == (([], []), ([], [])) and ctl['off_residue'](core=False, guard=False, s=state) == []
        ctl['install_routes'](state)
        assert routing() == held, 'a clean ON after OFF did not put back the same rules and routes'
        # The rule at 18402 of the controllers before 2026-11-28, for every input device. attach's own
        # step (install_routes without replacing, as attach_routes runs it for attach) refuses it and
        # changes nothing. ON's (install_routes as on() runs it), recorded command by command through
        # the test's run, adds this one's first, which the kernel lists behind the old one, and then
        # deletes the old one by its own selector, which takes the first rule it matches.
        old = ('pref', '18402', 'lookup', '20260')
        for family in ('-4', '-6'):
            run([IP, family, 'rule', 'del', 'pref', '18402', 'iif', 'lo', 'lookup', '20260'])
            run([IP, family, 'rule', 'add', *old])
        before = routing()
        assert [ctl['legacy_rule'](r) and ctl['owned_rule'](r, state, family) for family in ('-4', '-6')
                for r in ctl['rules'](family) if r.get('priority') == 18402] == [True, True]
        refused(lambda: ctl['install_routes'](state, replace_legacy=False),
                '策略路由优先级 18402（-4）上仍是上一版本的规则（不限入口设备）；guard 保留，拒绝附加路由。'
                '请执行 xq_proxyon 替换它', 'attach over the old rule at 18402')
        assert routing() == before, 'a refused attach changed routing'
        commands, between, inner = [], {}, scope['run']

        def recorded(args, **kwargs):
            commands.append(list(args))
            result = inner(args, **kwargs)
            if list(args[2:6]) == ['rule', 'add', 'pref', '18402']:
                between[args[1]] = [r for r in json.loads(run([IP, '-N', '-j', args[1], 'rule', 'show']))
                                    if r['priority'] == 18402]
            return result

        scope['run'] = recorded
        try:
            ctl['install_routes'](state)
        finally:
            scope['run'] = inner
        assert routing() == held, routing()
        for family in ('-4', '-6'):
            changes = [command[3:] for command in commands if command[1:3] == [family, 'rule']]
            assert changes == [['add', 'pref', '18402', 'iif', 'lo', 'lookup', '20260'],
                               ['del', 'pref', '18402', 'lookup', '20260']], (family, changes)
            assert between[family] == [{'priority': 18402, 'src': 'all', 'table': '20260'},
                                       {'priority': 18402, 'src': 'all', 'iif': 'lo', 'table': '20260'}], between
        # The old one behind this one's: its selector would take this one's first, so ON refuses; OFF
        # removes both. Ahead of it (an ON stopped between its add and its delete): ON deletes it alone.
        run([IP, '-4', 'rule', 'add', *old])
        before = routing()
        refused(lambda: ctl['install_routes'](state),
                '策略路由优先级 18402（-4）上，上一版本的规则排在本功能的规则之后，无法只删除它；guard 保留，'
                '拒绝覆盖。请执行 xq_proxyoff 删除两者，再执行 xq_proxyon', 'ON with the old rule behind this one\'s')
        assert routing() == before, 'a refused ON changed routing'
        ctl['remove_routes'](state)
        assert routing() == (([], []), ([], [])), routing()
        ctl['install_routes'](state)
        run([IP, '-4', 'rule', 'del', 'pref', '18402', 'iif', 'lo', 'lookup', '20260'])
        run([IP, '-4', 'rule', 'add', *old])
        run([IP, '-4', 'rule', 'add', 'pref', '18402', 'iif', 'lo', 'lookup', '20260'])
        ctl['install_routes'](state)
        assert routing() == held, routing()
        print('PASS: ON puts in exactly this feature\'s rules (DNS, private ranges, TUN return, core UID, iif lo to '
              'table 20260; IPv6: DNS refused, private ranges, iif lo), each listed as the controller owns it (main '
              'as 254, no length for 255.255.255.255, the IPv6 DNS action as 7); ON again changes nothing, OFF '
              'leaves nothing, a clean ON puts back the same; the old rule at 18402 is refused by attach\'s own '
              'step (install_routes without replacing), which changes nothing, and replaced by ON\'s: per family '
              'ours added first (listed behind the old one), then the old one deleted by its own selector, leaving '
              'exactly the wanted rules; behind ours ON refuses it, changing nothing, and OFF removes both; ahead '
              'of ours ON deletes it alone', flush=True)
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
        # The private ranges keep main, by the physical interface, for every UID; DNS goes to table
        # 20260 whatever its destination (before any TUN: the blackhole), another port does not; a ULA
        # keeps main too.
        for destination in ('10.1.2.3', '172.21.32.1', '192.168.1.1', '169.254.1.1', '224.0.0.251', '255.255.255.255'):
            for uid in (app, route_core):
                code, got = route_get(destination, uid=uid)
                assert code == 0 and got['dev'] == 'test-wan', (destination, uid, code, got)
        for proto in (socket.IPPROTO_UDP, socket.IPPROTO_TCP):
            for destination in ('192.168.1.1', '172.21.32.1', '10.1.2.3', PUBLIC_DNS):
                assert route_errno(destination, uid=app, proto=proto, dport=53) == errno.EINVAL, (destination, proto)
            assert route_errno('192.168.1.1', uid=app, proto=proto, dport=853) == 0
        assert route_get('fd00::1', uid=app, family='-6')[1]['dev'] == 'test-wan'
        assert ctl['route_issues'](state) == ['IPv4 默认路由未正确指向 TUN'], ctl['route_issues'](state)
        print('PASS: rules and the resident blackhole go in without a TUN: an application UID\'s IPv4 that no '
              'socket ties to a device ends in the blackhole (EINVAL), never the main table; tied to the physical '
              'interface, the kernel takes it as on-link there (without the blackhole: by the main table\'s '
              'gateway), so only the guard\'s socket-owner reject stops it; the core keeps main; loopback, own '
              'addresses and 10.255.255.254 stay local; the private ranges keep main for every UID, DNS to them '
              'ends in the blackhole, another port of theirs does not; IPv6 is unreachable for every UID but to a '
              'ULA', flush=True)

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
        for proto in ('udp', 'tcp'):
            assert route_get('192.168.1.1', uid=app, extra=('ipproto', proto, 'dport', '53'))[1]['dev'] == 'xq-tun'
        assert route_get('192.168.1.1', uid=app)[1]['dev'] == 'test-wan'
        assert ctl['route_issues'](state) == [] and ctl['tun_ipv6_issue']() is None
        print('PASS: attach waits for a real TUN with exactly 172.30.255.1/30 that is up, turns IPv6 off on that '
              'TUN alone before it is up, and adds only the TUN route; DNS to a private address goes into it, the '
              'rest of the private ranges does not', flush=True)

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

        # attach as the core unit runs it: prepare, before the core starts, records what it loads for
        # this start ($INVOCATION_ID); attach, once the core holds its entry and its TUN, gives the TUN
        # its route and confirms the record, and leaves the state as it was. A start whose
        # configuration changed after prepare gets no route.
        invocation = os.urandom(16).hex()
        core_entry = echo(route_core, '127.0.0.1', ctl['DNS_PORT'], 'core')
        children.append(core_entry)
        SYSTEMD.update(main_pid=str(core_entry.pid), invocation=invocation)
        scope['CONF'].write_text(ctl['config_text'](state))
        ctl['save'](state)
        os.environ['INVOCATION_ID'] = invocation
        try:
            for changed in (False, True):
                run([IP, 'route', 'del', 'default', 'dev', 'xq-tun', 'table', '20260'])
                ctl['prepare']()
                record = ctl['core_record']()
                assert record == {'invocation': invocation, **ctl['disk_identity'](), 'loaded': False}, record
                info = os.stat(ctl['core_record_path']())
                assert (info.st_uid, info.st_mode & 0o777) == (0, 0o600), info
                saved, held = scope['STATEFILE'].read_bytes(), routing()
                if changed:
                    scope['CONF'].write_text(ctl['config_text'](state) + '\n')
                    refused(ctl['attach'], ctl['NOT_RECORDED'], 'attach of a start whose configuration changed')
                    assert routing() == held and ctl['core_record']() == record, 'a refused attach changed something'
                else:
                    ctl['attach']()
                    assert ctl['core_record']() == dict(record, loaded=True), ctl['core_record']()
                    assert route_get(PUBLIC, uid=app)[1]['dev'] == 'xq-tun'
                    assert ctl['record_issues'](ctl['disk_identity']()) == []
                    SYSTEMD['invocation'] = os.urandom(16).hex()      # a start of the unit since
                    assert ctl['record_issues'](ctl['disk_identity']()) == [ctl['NO_RECORD']]
                    SYSTEMD['invocation'] = invocation
                assert scope['STATEFILE'].read_bytes() == saved, 'attach saved the state'
            ctl['core_record_path']().unlink(missing_ok=True)
            scope['CONF'].write_text(json.dumps(dict(ctl['config'](state), log={'level': 'info'})))
            refused(ctl['prepare'],
                    f'代理核心配置 {scope["CONF"]} 不是控制器按状态记录生成的配置（被改动或写坏）；拒绝启动核心。'
                    '请执行 xq_proxyon 重新生成', 'prepare with an altered configuration')
            assert ctl['core_record']() is None
        finally:
            os.environ.pop('INVOCATION_ID', None)
            SYSTEMD.update(main_pid='0', invocation='')
            stopped([core_entry])
            scope['CONF'].unlink(missing_ok=True)
            ctl['core_record_path']().unlink(missing_ok=True)
        ctl['attach_routes'](state)
        print('PASS: as the core unit runs them, prepare verifies CONF against config(load()) and records this start '
              '(its $INVOCATION_ID, the digests of the configuration and binary, not loaded; root\'s file, 0600), '
              'refusing an altered CONF without writing a record, and attach routes the TUN, confirms the record and '
              'saves no state; status takes it as this start\'s only for the unit\'s InvocationID; a configuration '
              'changed after prepare gets no route', flush=True)

        # Reverse-path filtering, against the kernel's own input lookup of Karing's reply, from a Windows
        # host outside LAN_V4 (the realistic one, inside it, is windows_initiated()'s).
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
                assert ctl['rp_filter_issue']('test-wan', HOST) == (None if accepted else strict), (every, wan)
                # Without a host on record, fail-closed: as for one outside LAN_V4. One inside it: never.
                assert ctl['rp_filter_issue']('test-wan') == (None if accepted else strict), (every, wan)
                assert ctl['rp_filter_issue']('test-wan', WIN) is None, (every, wan)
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
        print('PASS: with the Windows host outside LAN_V4, strict reverse-path filtering on the physical interface '
              '(all or its own, the larger counts) makes the kernel reject Karing\'s reply, loose and off pass it, '
              'strict on the TUN passes; status reports exactly the strict physical case (and nothing for a host '
              'in LAN_V4) and writes no rp_filter', flush=True)

        # OFF: exactly this feature's rules and routes go; someone else's at the same places stay.
        mine = routing()
        foreign = ([IP, 'rule', 'add', 'pref', '18402', 'from', '192.0.2.0/24', 'lookup', '20260'],
                   [IP, 'rule', 'add', 'pref', '18390', 'iif', 'test-wan', 'to', '10.0.0.0/8', 'lookup', 'main'],
                   [IP, 'rule', 'add', 'pref', '18388', 'iif', 'test-wan', 'ipproto', 'udp', 'dport', '53',
                    'lookup', '20260'],
                   [IP, '-6', 'rule', 'add', 'pref', '18391', 'iif', 'test-wan', 'to', 'fe80::/10', 'lookup', 'main'],
                   [IP, 'route', 'add', '192.0.2.0/24', 'dev', 'test-wan', 'table', '20260'],
                   [IP, 'route', 'add', 'blackhole', 'default', 'metric', '7', 'table', '20260'],
                   [IP, '-6', 'route', 'add', '2001:db8:5::/64', 'dev', 'test-wan', 'table', '20260'])
        for command in foreign:
            run(command)
        everything = routing()
        theirs = tuple(tuple([item for item in listed if item not in kept] for listed, kept in zip(both, mine_both))
                       for both, mine_both in zip(everything, mine))
        assert [len(part) for family in theirs for part in family] == [3, 2, 1, 1], theirs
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
        # behind one). The kernel deletes the first rule a selector matches, and whatever the selector
        # does not name (an input device for the old rule at 18402, a mark) matches any.
        lan_rule = ['18390', 'iif', 'lo', 'to', '10.0.0.0/8', 'lookup', 'main']
        for theirs_rule, ours_rule, completes in (
                (['18402', 'from', '192.0.2.0/24', 'lookup', 'main'], ['18402', 'iif', 'lo', 'lookup', '20260'], True),
                (['18402', 'iif', 'test-wan', 'lookup', '20260'], ['18402', 'iif', 'lo', 'lookup', '20260'], True),
                (['18402', 'iif', 'test-wan', 'lookup', '20260'], ['18402', 'lookup', '20260'], False),
                (['18402', 'fwmark', '0x1', 'iif', 'lo', 'lookup', '20260'], ['18402', 'iif', 'lo', 'lookup', '20260'],
                 False),
                (['18390', 'iif', 'test-wan', 'to', '10.0.0.0/8', 'lookup', 'main'], lan_rule, True),
                (['18390', 'fwmark', '0x1', 'iif', 'lo', 'to', '10.0.0.0/8', 'lookup', 'main'], lan_rule, False)):
            run([IP, 'rule', 'add', 'pref', *theirs_rule])
            run([IP, 'rule', 'add', 'pref', *ours_rule])
            listed = ours('-4')[0]
            assert [ctl['owned_rule'](r, state, '-4') for r in listed] == [False, True], listed
            if completes:
                ctl['remove_routes'](state)
            else:
                refused(lambda: ctl['remove_routes'](state),
                        f'本功能的 -4 策略路由删除失败；guard 保留：优先级 {theirs_rule[0]} 上排在本功能规则之前的另一条'
                        '规则也符合它的删除条件，删除会先删掉那一条；请先移走那条规则', 'removal behind a matching rule')
            assert ours('-4')[0] == (listed[:1] if completes else listed), (theirs_rule, ours_rule, ours('-4')[0])
            run([IP, 'rule', 'del', 'pref', *theirs_rule])
            ctl['remove_routes'](state)
            assert routing() == (([], []), ([], []))
        print('PASS: OFF route removal deletes exactly this feature\'s rules, TUN route, blackhole and IPv6 '
              'unreachable, keeps someone else\'s rules and routes at the same priorities and table (DNS and '
              'private-range priorities included; ahead of ours too: deleted past one its selector skips, another '
              'input device, kept with ours behind one it matches, a mark, or for the old rule any device), and '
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
    far.close()
    run([IP, 'address', 'del', WSL_DNS + '/32', 'dev', 'lo'])
    assert [item['ifname'] for item in json.loads(run([IP, '-j', 'link', 'show']))] == ['lo']
    assert routing() == (([], []), ([], [])) and run([NFT, 'list', 'ruleset']) == ''
    assert {name: sysctl(f'ipv4/conf/{name}/rp_filter') for name in ('all',)} == {'all': rp_before['all']}


def guard_listing(ctl, scope, full):
    """guard_loaded() against real nft -j list tables: True when inet xq_proxy is loaded, False in an
    empty ruleset, after deleting inet xq_proxy, and when tables of another family (ip xq_proxy) or
    another name (inet filter) are loaded without it (control: True once inet xq_proxy is loaded
    beside them); raises RuntimeError, never returning False, when nft -j list tables fails or its
    output cannot be parsed."""
    state = {'uid': CORE_UID if full else NOBODY, 'host': HOST, 'interface': 'test-wan', 'port': 4066}
    run([IP, 'link', 'set', 'lo', 'up'])
    inner = scope['run']
    try:
        assert ctl['guard_loaded']() is False
        ctl['install_guard'](state)
        assert ctl['guard_loaded']() is True
        run([NFT, 'delete', 'table', 'inet', TABLE])
        assert ctl['guard_loaded']() is False
        run([NFT, 'add', 'table', 'ip', TABLE])
        run([NFT, 'add', 'table', 'inet', 'filter'])
        listed = {(item['table']['family'], item['table']['name'])
                  for item in json.loads(run([NFT, '-j', 'list', 'tables']))['nftables'] if 'table' in item}
        assert listed == {('ip', TABLE), ('inet', 'filter')}, listed
        assert ctl['guard_loaded']() is False
        ctl['install_guard'](state)
        assert ctl['guard_loaded']() is True
        for family, name in (('ip', TABLE), ('inet', 'filter')):
            run([NFT, 'delete', 'table', family, name])
        assert ctl['guard_loaded']() is True
        for reply, said in (
                (subprocess.CompletedProcess([NFT, '-j', 'list', 'tables'], 1, '',
                                             'netlink: Error: cache initialization failed\n'),
                 '无法列出 nft 规则表，无法核实防直连规则：netlink: Error: cache initialization failed'),
                (subprocess.CompletedProcess([NFT, '-j', 'list', 'tables'], 2, '', ''),
                 '无法列出 nft 规则表，无法核实防直连规则：exit 2'),
                (subprocess.CompletedProcess([NFT, '-j', 'list', 'tables'], 0, 'not-json\n', ''),
                 'nft -j list tables 的输出无法解析，无法核实防直连规则'),
                (subprocess.CompletedProcess([NFT, '-j', 'list', 'tables'], 0, '{}', ''),
                 'nft -j list tables 的输出无法解析，无法核实防直连规则')):
            def wrapped(args, **kwargs):
                if list(args) == [NFT, '-j', 'list', 'tables']:
                    return reply
                return inner(args, **kwargs)
            scope['run'] = wrapped
            try:
                refused(ctl['guard_loaded'], said, 'guard_loaded over broken nft listing')
            finally:
                scope['run'] = inner
        assert scope['run'] is inner and ctl['guard_loaded']() is True
        run([NFT, 'delete', 'table', 'inet', TABLE])
        assert ctl['guard_loaded']() is False
        print('PASS: guard_loaded() reads real nft -j list tables: True when inet xq_proxy is loaded, False after '
              'nft delete table inet xq_proxy and when ip xq_proxy and inet filter are loaded without it (control: '
              'True with inet xq_proxy beside them), and raises RuntimeError when nft -j list tables fails or '
              'cannot be parsed', flush=True)
    finally:
        scope['run'] = inner
        for family, name in (('inet', TABLE), ('ip', TABLE), ('inet', 'filter')):
            run([NFT, 'delete', 'table', family, name], check=False)
    fresh()


def check_verdicts(ctl, scope, full):
    """check() (2026-12-10, revision E, item 5) by the guard as the real kernel lists it, ON with the core
    not running, so that status always names something and check never says 0. The guard the controller
    loaded and recorded is verified, 1, also once packets have hit its counters (the listing it digests
    is stateless); so is its block-only form, so recorded. Once the guard is not what was recorded, 2: an
    accept rule inserted ahead of its rejects, or a public address added to its private set (altered),
    through either of which an application's datagram to a public address, rejected before, now leaves
    by the physical interface; its output chain flushed (altered too, with the same note), through which
    the datagram still does not leave: the chain's policy drop stays, the note's example; the ruleset
    flushed (missing). OFF: 3, after the whole status OFF, which sends no packet (no default DNS probe,
    nothing run as the core account)."""
    guard_uid = CORE_UID if full else NOBODY        # rootless, every test process is an application
    app = APP_UID if full else 0
    state = {'uid': guard_uid, 'host': HOST, 'interface': 'test-wan', 'port': 4066}
    run([IP, 'link', 'set', 'lo', 'up'])
    far = far_end('test-wan')
    inner, dns_probe = scope['run'], scope['dns_probe']

    def verdict():
        """check's exit status and its own lines, from its result on (status' come first)."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ctl['check']()
        lines = out.getvalue().splitlines()
        first = [index for index, line in enumerate(lines) if line.startswith('检查结果：')]
        assert len(first) == 1 and lines[first[0]].startswith(f'检查结果：{code}（'), out.getvalue()
        return code, lines[first[0]:]

    def leaves():
        """Whether an application's datagram to a public address left by the physical interface; the
        guard's reject (EPERM) lets nothing out."""
        before = counted('public_wan')[0]
        result = probe(app, PUBLIC, 9)
        left = counted('public_wan')[0] > before
        assert left == (result.get('errno') != errno.EPERM), result
        return left

    try:
        run([IP, 'link', 'set', 'test-wan', 'up'])
        run([IP, 'address', 'add', US + '/24', 'dev', 'test-wan'])
        run([IP, 'route', 'add', 'default', 'via', HOST, 'dev', 'test-wan'])
        load_exits([('public_wan', f'ip daddr {PUBLIC} oifname "test-wan"')])
        scope['ENABLED'].write_text('on\n')
        for dns_active, condition in ((False, 'blocking'), (True, 'full')):
            ctl['install_guard'](state, dns_active=dns_active)
            ctl['save'](dict(state, phase='active'))
            assert ctl['guard_condition'](state) == condition
            assert verdict()[0] == 1, condition
        rejected = reject_hits()
        assert not leaves()
        assert reject_hits() > rejected, 'the datagram did not hit the guard'
        assert ctl['guard_condition'](state) == 'full' and verdict()[0] == 1
        for label, damage in (('an accept rule inserted',
                               [NFT, 'insert', 'rule', 'inet', TABLE, 'output', 'oifname', 'test-wan', 'accept']),
                              ('a public address in the private set',
                               [NFT, 'add', 'element', 'inet', TABLE, 'lan_v4', f'{{ {PUBLIC} }}'])):
            ctl['install_guard'](state)
            ctl['save'](dict(state, phase='active'))
            assert not leaves(), label
            run(damage)
            assert ctl['guard_condition'](state) == 'altered', label
            code, lines = verdict()
            assert code == 2 and lines[1].startswith('说明：规则被改动不一定会直连'), (label, lines)
            assert leaves(), label + ': the datagram was not let out'
        # nft flush chain of the guard's output chain (2026-12-10, revision E, item 5): altered, said with
        # the note, and still nothing leaves: the chain keeps its policy drop.
        ctl['install_guard'](state)
        ctl['save'](dict(state, phase='active'))
        assert not leaves(), 'before nft flush chain'
        run([NFT, 'flush', 'chain', 'inet', TABLE, 'output'])
        assert ctl['guard_condition'](state) == 'altered'
        code, lines = verdict()
        assert code == 2 and lines[:2] == ['检查结果：2（已加载的防直连规则与记录不一致：无法确认没有直连）',
                                           ctl['ALTERED_NOTE']], lines
        assert not leaves(), 'nft flush chain: the datagram was let out'
        run([NFT, 'flush', 'ruleset'])
        assert ctl['guard_condition'](state) == 'missing'
        code, lines = verdict()
        assert code == 2 and lines[0] == '检查结果：2（防直连规则表缺失：DNS 和绑定物理网卡的程序可能正在直连）', lines
        load_exits([('public_wan', f'ip daddr {PUBLIC} oifname "test-wan"')])
        assert leaves()
        scope['ENABLED'].unlink()
        # OFF (2026-12-10, revision E, item 5): status OFF runs, and sends nothing; nothing of this feature
        # left, then the block-only guard of an OFF that did not complete left loaded.
        for leftover, said in ((False, '检查结果：3（代理为 OFF：不经代理，按设计直连）'),
                               (True, '检查结果：3（代理为 OFF：不经代理；上文列出的问题可能让网络不通或让 xq_proxyon 被拒绝，'
                                      '请按上文处理）')):
            if leftover:
                ctl['install_guard'](state, dns_active=False)
            listed, probed = [], []
            scope['run'] = lambda args, **kwargs: listed.append(args) or inner(args, **kwargs)
            scope['dns_probe'] = lambda *args, **kwargs: probed.append(args) or (True, 'not to be sent')
            code, lines = verdict()
            scope['run'], scope['dns_probe'] = inner, dns_probe
            assert (code, lines) == (3, [said]), (leftover, code, lines)
            assert listed and probed == [] and not [args for args in listed if args[0] == ctl['RUNUSER']], listed
        print('PASS: check() over the real kernel\'s listing, ON with the core not running: the recorded guard and '
              'its block-only form are verified (1), its counters moving after a rejected datagram included; an '
              'accept rule inserted or a public address added to the private set is altered (2, with the note), '
              'and the datagram the guard rejected leaves by the physical interface; nft flush chain of its output '
              'chain is altered (2, with the note) and the datagram still does not leave (policy drop); nft flush '
              'ruleset is missing (2); OFF is 3 after status OFF, no default DNS probe, nothing run as the core '
              'account, in the line for an OFF with something listed once its block-only guard is left', flush=True)
    finally:
        scope['run'], scope['dns_probe'] = inner, dns_probe
        far.close()
        run([NFT, 'flush', 'ruleset'])
        for path in (scope['ENABLED'], scope['STATEFILE']):
            path.unlink(missing_ok=True)
    fresh()


def foreign_tun_check(ctl):
    """foreign_tun() against the real kernel in a clean OFF (no core running): None with lo alone and
    with another TUN device (control), RuntimeError naming xq-tun when ip tuntap add dev xq-tun mode tun
    has created a persistent TUN of that name, and None again once ip link del xq-tun removes it."""
    said = ('已有名为 xq-tun 的网络接口，而代理核心没有运行：它不是本功能的；拒绝启用。'
            '请先查明是哪个程序创建了它（ip -d link show xq-tun）')
    run([IP, 'link', 'set', 'lo', 'up'])
    try:
        assert ctl['foreign_tun']() is None
        run([IP, 'tuntap', 'add', 'dev', 'other-tun', 'mode', 'tun'])
        assert ctl['foreign_tun']() is None
        run([IP, 'link', 'del', 'other-tun'])
        run([IP, 'tuntap', 'add', 'dev', 'xq-tun', 'mode', 'tun'])
        refused(ctl['foreign_tun'], said, 'foreign_tun with persistent xq-tun')
        run([IP, 'link', 'del', 'xq-tun'])
        assert ctl['foreign_tun']() is None
        print('PASS: in a clean state with no core running, foreign_tun() ignores another TUN (control), raises '
              'RuntimeError naming xq-tun when ip tuntap add dev xq-tun mode tun creates one, and succeeds once '
              'ip link del xq-tun removes it', flush=True)
    finally:
        for name in ('xq-tun', 'other-tun'):
            run([IP, 'link', 'del', name], check=False)
    fresh()


class Karing:
    """The Karing stand-in at HOST:4066 behind the veth pair test-wan, in a network namespace of its own:
    the Windows host outside LAN_V4."""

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


class Node:
    """A host in a network namespace of its own (NODE) at the other end of a veth pair: link is its
    end here (a port of master, when given), peer its end there, which inside sets up."""

    def __init__(self, link, peer, inside, listen=(), *, master=None):
        self.link = link
        self.process = subprocess.Popen([sys.executable, '-I', '-u', '-c', NODE], stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            assert read_line(self.process) == {'unshared': True}
            run([IP, 'link', 'add', link, 'type', 'veth', 'peer', 'name', peer])
            run([IP, 'link', 'set', peer, 'netns', str(self.process.pid)])
            if master:
                run([IP, 'link', 'set', link, 'master', master])
            self.process.stdin.write(json.dumps({'ip': inside, 'listen': list(listen)}) + '\n')
            self.process.stdin.flush()
            assert read_line(self.process) == {'ready': True}
        except BaseException:
            self.close()
            raise

    def ask(self, **command):
        self.process.stdin.write(json.dumps(command) + '\n')
        self.process.stdin.flush()
        return read_line(self.process, timeout=10)

    def answered(self):
        """The labels of its listeners that have answered since it was last asked."""
        return self.ask(op='answered')['answered']

    def close(self):
        run([IP, 'link', 'delete', self.link], check=False)
        stopped([self.process])


def far_end(link):
    """The other end of a physical interface stand-in, up in a network namespace that nothing else uses."""
    return Node(link, 'far0', [['link', 'set', 'lo', 'up'], ['link', 'set', 'far0', 'up']])


def windows(*, ipv6=False, up=True):
    """The Windows host of WSL's NAT network behind test-wan, this side at WSL_IP/20: Karing at WIN:4066;
    a listener at WIN, at WIN_OTHER beside it, at the LAN host and at the public addresses behind it
    (on its lo); a DNS server at each of WIN, LAN_HOST and PUBLIC. With ipv6, WIN6 and ULA_WIN as the
    only addresses of its end, a listener and a DNS server there, and this side's own IPv6 on (ULA_WSL
    besides its link-local); without, none on this side. up=False leaves this side down, for what
    the kernel sends as it comes up (bring_up())."""
    inside = [['link', 'set', 'lo', 'up'],
              *(['address', 'add', f'{address}/32', 'dev', 'lo'] for address in (LAN_HOST, PUBLIC, PUBLIC_B)),
              ['address', 'add', f'{WIN}/20', 'dev', 'win0'], ['address', 'add', f'{WIN_OTHER}/20', 'dev', 'win0']]
    listen = [['karing', WIN, 4066], ['win', WIN, 9999], ['win-other', WIN_OTHER, 9999], ['lan', LAN_HOST, 9999],
              ['public', PUBLIC, 9999], ['public-b', PUBLIC_B, 9999],
              ['win-dns', WIN, 53], ['lan-dns', LAN_HOST, 53], ['public-dns', PUBLIC, 53]]
    if ipv6:
        inside += [['link', 'set', 'win0', 'addrgenmode', 'none'],
                   ['-6', 'address', 'add', f'{WIN6}/64', 'dev', 'win0', 'nodad'],
                   ['-6', 'address', 'add', f'{ULA_WIN}/64', 'dev', 'win0', 'nodad']]
        listen += [['win6', '::', 9996], ['dns6', '::', 53]]
    inside += [['link', 'set', 'win0', 'up'], ['route', 'add', 'default', 'via', WSL_IP]]
    node = Node('test-wan', 'win0', inside, listen)
    try:
        if not ipv6:
            # The kernel's own neighbour and router messages stay out of every count.
            set_sysctl('ipv6/conf/test-wan/disable_ipv6', '1')
        run([IP, 'address', 'add', f'{WSL_IP}/20', 'dev', 'test-wan'])
        if ipv6:
            run([IP, '-6', 'address', 'add', f'{ULA_WSL}/64', 'dev', 'test-wan', 'nodad'])
        if up:
            bring_up(ipv6=ipv6)
    except BaseException:
        node.close()
        raise
    return node


def bring_up(*, ipv6=False):
    """test-wan up, by the Windows host as the default gateway (with ipv6, for IPv6 as well)."""
    run([IP, 'link', 'set', 'test-wan', 'up'])
    run([IP, 'route', 'add', 'default', 'via', WIN, 'dev', 'test-wan'])
    if ipv6:
        run([IP, '-6', 'route', 'add', 'default', 'via', WIN6, 'dev', 'test-wan'])


def container(name, address):
    """A container on the bridge test-br, by BRIDGE_IP as its gateway, with a listener on port 80:
    name is its veth end here, a port of the bridge, and name0 its end inside."""
    node = Node(name, name + '0', [['link', 'set', 'lo', 'up'], ['address', 'add', f'{address}/16', 'dev', name + '0'],
                                   ['link', 'set', name + '0', 'up'], ['route', 'add', 'default', 'via', BRIDGE_IP]],
                [[name, '0.0.0.0', 80]], master='test-br')
    try:
        set_sysctl(f'ipv6/conf/{name}/disable_ipv6', '1')
        run([IP, 'link', 'set', name, 'up'])
    except BaseException:
        node.close()
        raise
    return node


class On:
    """This namespace as an ON leaves it in the realistic topology, by the controller's own steps:
    the ON marker, the guard, the rules and resident routes for the core UID on record, and the TUN
    with its route while present (attach()). Each role has its test UIDs: as root an application is
    APP_UID and the core CORE_UID, under one guard and one set of rules. Rootless uid 0 is both, in
    turn: an application under the guard of a core UID that no process has, without the rule that
    drops answers from the entry by other UIDs' sockets (the entry stand-in has uid 0 too), and
    without rule 18401; the core under the guard and the rules for uid 0."""

    def __init__(self, ctl, scope, full):
        self.ctl, self.scope, self.full = ctl, scope, full
        self.state = {'uid': CORE_UID if full else 0, 'host': WIN, 'interface': 'test-wan', 'port': 4066}
        self.app, self.core = (APP_UID, CORE_UID) if full else (0, 0)
        self.tun, self.role = None, 'app'
        scope['ENABLED'].write_text('on\n')
        ctl['install_guard'](self.state)
        self.become('app')

    @property
    def guard_uid(self):
        """The core UID of the guard loaded for the current role."""
        return self.state['uid'] if self.full or self.role == 'core' else NOBODY

    def guard(self):
        """The guard of the current role, as it is loaded for it."""
        text = self.ctl['guard_text'](dict(self.state, uid=self.guard_uid))
        if self.guard_uid == NOBODY:
            text = without(text, f'th sport {self.ctl["DNS_PORT"]} meta skuid != {NOBODY} counter drop')
        return text

    def routes(self):
        """The controller's rules and resident routes; rootless, for an application without rule 18401."""
        self.ctl['install_routes'](self.state)
        if self.guard_uid == NOBODY:
            run([IP, 'rule', 'del', 'pref', '18401', 'uidrange', '0-0', 'lookup', 'main'])

    def become(self, role):
        """The guard and the rules of role, loaded anew: every counter of the guard at 0."""
        self.role = role
        load_guard(self.guard())
        self.routes()

    def attach(self, present):
        """The TUN as a running core holds it, given its route by attach's own step (under the
        controller's guard for the state on record); or gone with the core, its route with it. Then
        the guard and rules of the current role again."""
        if present and self.tun is None:
            self.tun = Tun(address=self.ctl['TUN_ADDRESS'], up=True, ipv6=False)
            self.ctl['install_guard'](self.state)
            self.ctl['attach_routes'](self.state)
        elif not present and self.tun is not None:
            self.tun.close()
            self.tun = None
        self.become(self.role)

    def close(self):
        if self.tun is not None:
            self.tun.close()
            self.tun = None
        self.ctl['remove_routes'](self.state)
        run([NFT, 'delete', 'table', 'inet', TABLE], check=False)
        for path in (self.scope['ENABLED'], self.scope['STATEFILE']):
            path.unlink(missing_ok=True)


def core_connections(ctl):
    """With the Windows host outside LAN_V4, where the private-range accepts do not cover Karing and
    only the core-mark rules do: what the kernel sends for a connection the core began once the
    core's socket is closed: the ACK of a closed socket (TIME_WAIT, orphan), an orphan's last data
    and FIN, an ICMP error for a late datagram. Karing gets all of it. No application socket gets
    through on the core mark, a flow Karing began never counts as the core's even with the mark,
    and the core answering on such a flow does not mark it; the core's sockets reach nothing but
    Karing (the core's socket reject). Controls: the guard without the mark rules reproduces the
    rejected last ACK (Karing stuck in LAST_ACK, retransmitting its FIN); each protection taken out
    lets its packet through. Mode-independent: uid 0 is the core, then (guard reloaded for an
    unmapped core UID) an application."""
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

        # The core's sockets reach Karing alone: another address of its host is refused by the core's
        # socket reject before the final one, by UDP (the send fails, EPERM) and by TCP (its ICMP error,
        # EHOSTUNREACH).
        load_guard(ctl['guard_text'](core))
        final, rejected = last_rule_hits(), rule_hits('output', CORE_REJECT.format(0))
        assert past_karing() == (errno.EPERM, errno.EHOSTUNREACH), past_karing()
        assert rule_hits('output', CORE_REJECT.format(0)) >= rejected + 2, \
            'the core\'s packets past Karing did not reach the core\'s socket reject'
        assert last_rule_hits() == final, 'a packet of a core socket reached the final reject'
        # Controls: each rule that lets the core's packets out, without its destination test, lets
        # the same probe through to that address (refused there by its kernel, or sent). The core-mark
        # rules take only what no socket sends, behind the core's socket reject: their controls go
        # without it as well, so that the core's sockets reach them.
        by_mark = f'ct direction original {written}'
        socket_reject = 'meta skuid 0 counter reject with icmpx type admin-prohibited'
        for rule, through, before in (
                (f'meta skuid 0 ip daddr {HOST} tcp dport 4066 counter accept', (errno.EPERM, errno.ECONNREFUSED), None),
                (f'meta skuid 0 ip daddr {HOST} meta l4proto udp counter accept', (0, errno.EHOSTUNREACH), None),
                (f'oifname "test-wan" ip daddr {HOST} {by_mark} tcp dport 4066 counter accept',
                 (errno.EPERM, errno.ECONNREFUSED), socket_reject),
                (f'oifname "test-wan" ip daddr {HOST} {by_mark} meta l4proto udp counter accept',
                 (0, errno.EHOSTUNREACH), socket_reject)):
            guard = ctl['guard_text'](core) if before is None else without_rule(ctl['guard_text'](core), before)
            if before is not None:
                # Control of the control: the mark rule as generated still stops the probe at the final reject.
                load_guard(guard)
                assert past_karing() == (errno.EPERM, errno.EHOSTUNREACH), (rule, past_karing())
            load_guard(variant(guard, rule, rule.replace(f'ip daddr {HOST} ', '')))
            assert past_karing() == through, (rule, past_karing())
        print('PASS: the core\'s sockets bound to the physical interface reach Karing alone: UDP to another address '
              'of its host fails with EPERM and TCP to its port 4066 there with EHOSTUNREACH, both at the core\'s '
              'socket reject, before the final one; controls: without the destination test of either core accept '
              'rule, or (with the socket reject out) of either core-mark rule, the same probe gets through', flush=True)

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

def lan_direct(ctl, scope, full):
    """Decision 2 against the real kernel, in the realistic topology, with the TUN and with it gone:
    an application reaches the Windows host (WIN, and WIN_OTHER beside it) and the LAN host behind
    it by the physical interface, from this side's own address, and none of it goes into the TUN;
    a public destination goes into the TUN, or with it gone ends in the blackhole (EINVAL), never
    out by the physical interface. The core's sockets reach Karing (TCP 4066, UDP to its host) and
    nothing else there: the core's socket reject, not the final one. DNS to a private resolver (the
    LAN host, the Windows host) is translated to the entry and answered there, never seen on the
    physical interface; with the TUN gone it ends in the blackhole, by the DNS rules. With the guard
    table deleted those rules keep it in the TUN (or the blackhole), never out by the physical
    interface; control: without them it reaches the LAN host directly."""
    port, bit, dns = ctl['DNS_PORT'], ctl['CORE_MARK'], ctl['DNS_MARK']
    lan = {WIN: 'win', WIN_OTHER: 'win-other', LAN_HOST: 'lan'}
    run([IP, 'link', 'set', 'lo', 'up'])
    run([IP, 'address', 'add', WSL_DNS + '/32', 'dev', 'lo'])
    win = on = None
    children = []

    def tun_packets():
        """What went into the TUN since it was last read; nothing without one."""
        return on.tun.packets(0.3) if on.tun is not None else []

    def to_dns(packet):
        return any(check(packet, address, 53) for check in (udp_to, tcp_to) for address in (WIN, LAN_HOST))

    try:
        win = windows()
        load_exits([('lan_wan', f'ip daddr {{ {", ".join(lan)} }} oifname "test-wan"'),
                    ('lan_tun', f'ip daddr {{ {", ".join(lan)} }} oifname "xq-tun"'),
                    ('public_wan', f'ip daddr {PUBLIC} oifname "test-wan"'),
                    ('dns_wan', 'meta l4proto { tcp, udp } th dport 53 oifname "test-wan"')])
        on = On(ctl, scope, full)
        children.append(echo(on.core, '127.0.0.1', port, 'entry'))
        for present in (True, False):
            on.attach(present)
            on.become('app')
            where = 'with the TUN' if present else 'with the TUN gone'
            tun_packets()
            before = counted('lan_wan')[0]
            for tcp in (False, True):
                for address, label in lan.items():
                    result = probe(on.app, address, 9999, tcp=tcp)
                    assert result['reply'] == f'{label}@{WSL_IP}:query', (where, address, tcp, result)
            assert counted('lan_wan')[0] > before and counted('lan_tun') == (0,), (where, counted('lan_wan', 'lan_tun'))
            assert not [p for p in tun_packets() if socket.inet_ntoa(p[16:20]) in lan], where
            assert rule_hits('output', LAN_ACCEPT.format(on.guard_uid)) > 0, where
            assert sorted(win.answered()) == sorted([*lan.values()] * 2), where
            for tcp in (False, True):
                result = probe(on.app, PUBLIC, 9999, tcp=tcp)
                assert (result['reply'], result.get('errno')) == (None, None if present else errno.EINVAL), \
                    (where, tcp, result)
            sent = tun_packets()
            assert not present or ([p for p in sent if udp_to(p, PUBLIC, 9999)]
                                   and [p for p in sent if tcp_to(p, PUBLIC, 9999)]), where
            assert counted('public_wan') == (0,) and win.answered() == [], where
            for tcp in (False, True):
                for address in (LAN_HOST, WIN):
                    result = probe(on.app, address, tcp=tcp)
                    if present:
                        expect(result, 'entry', f'DNS to {address} {where} tcp={tcp}')
                        assert result['peer'] == [address, 53], result
                    else:
                        assert (result['reply'], result.get('errno')) == (None, errno.EINVAL), \
                            (where, address, tcp, result)
                expect(probe(on.app, WSL_DNS, tcp=tcp, source=WSL_DNS), 'entry', f'DNS to {WSL_DNS} {where} tcp={tcp}')
            assert counted('dns_wan') == (0,) and win.answered() == [], where
            assert not [p for p in tun_packets() if to_dns(p)], where
            on.become('core')
            final, rejected = last_rule_hits(), rule_hits('output', CORE_REJECT.format(on.guard_uid))
            for address, target, tcp, label in ((WIN, 4066, True, 'karing'), (WIN, 9999, False, 'win')):
                result = probe(on.core, address, target, tcp=tcp)
                assert result['reply'] == f'{label}@{WSL_IP}:query', (where, address, target, tcp, result)
            refusals = ((WIN, 9999, True), (WIN_OTHER, 9999, False), (WIN_OTHER, 9999, True), (LAN_HOST, 9999, False),
                        (LAN_HOST, 9999, True), (PUBLIC, 9999, False), (PUBLIC, 9999, True))
            for address, target, tcp in refusals:
                result = probe(on.core, address, target, tcp=tcp)
                assert (result['reply'], result.get('errno')) == (None, errno.EHOSTUNREACH if tcp else errno.EPERM), \
                    (where, address, target, tcp, result)
            assert rule_hits('output', CORE_REJECT.format(on.guard_uid)) >= rejected + len(refusals), where
            assert last_rule_hits() == final and sorted(win.answered()) == ['karing', 'win'], where
        print('PASS: while ON, with the TUN and with it gone, an application reaches the Windows host, another '
              'address beside it and a LAN host behind it by the physical interface from its own address, nothing of '
              'it into the TUN; public destinations go into the TUN (gone: the blackhole), never out by the physical '
              'interface; DNS to a private resolver is answered by the entry (gone: the blackhole), never seen there; '
              'the core reaches Karing (TCP 4066, UDP) and nothing else, at the core\'s socket reject', flush=True)

        # The guard gone (nft flush ruleset): DNS to a private resolver stays in the TUN by routing, or
        # with the TUN gone in the blackhole, never out by the physical interface. Control: without the
        # DNS rules it goes to the LAN host directly.
        on.attach(True)
        on.become('app')
        run([NFT, 'delete', 'table', 'inet', TABLE])
        for present in (True, False):
            where = 'guard gone, ' + ('with the TUN' if present else 'with the TUN gone')
            if not present:
                on.tun.close()
                on.tun = None
            tun_packets()
            for tcp in (False, True):
                result = probe(on.app, LAN_HOST, tcp=tcp)
                assert (result['reply'], result.get('errno')) == (None, None if present else errno.EINVAL), \
                    (where, tcp, result)
            sent = tun_packets()
            assert not present or ([p for p in sent if udp_to(p, LAN_HOST, 53)]
                                   and [p for p in sent if tcp_to(p, LAN_HOST, 53)]), where
            assert counted('dns_wan') == (0,) and win.answered() == [], where
        for priority in (18388, 18389):
            run([IP, 'rule', 'del', 'pref', str(priority), *ctl['rule_words']('-4', priority)])
        for tcp in (False, True):
            result = probe(on.app, LAN_HOST, tcp=tcp)
            assert result['reply'] == f'lan-dns@{WSL_IP}:query', ('control: without the DNS rules', tcp, result)
        assert counted('dns_wan')[0] > 0 and win.answered() == ['lan-dns', 'lan-dns']
        print('PASS: with the guard table deleted, DNS to a private resolver goes into the TUN by routing (TUN gone: '
              'the blackhole), never out by the physical interface; control: without the DNS rules it reaches the '
              'LAN host directly', flush=True)
    finally:
        stopped(children)
        if on is not None:
            on.close()
        if win is not None:
            win.close()
        run([NFT, 'delete', 'table', 'inet', EXITS], check=False)
        run([IP, 'address', 'del', WSL_DNS + '/32', 'dev', 'lo'], check=False)
        forget(('--zone', '20262'), ('--mark', f'{dns:#x}/{dns:#x}'), ('--mark', f'{bit:#x}/{bit:#x}'))
    fresh()


def path_verification(ctl, scope, full):
    """route_get() and path_issues() against the real kernel in the realistic WSL topology, with every
    rule and route of this feature installed and the TUN up and routed: path_issues() returns [] while
    route_get() reports (device, table) for public IPv4, private DNS, Windows direct and the core UID's
    path to Karing; a foreign rule ahead of ours into table 100, a UDP-only DNS rule ahead of 18388 into
    main (leaving TCP 53 in the TUN), and rules ahead of 18401 that make the core UID's path to Karing
    unreachable or send it into table 20260 are each caught with the exact message while route_issues()
    stays empty, and removing each restores []."""
    suffix = '；可能有其他程序的策略路由或路由排在本功能之前'
    dns_hijack = ['pref', '200', 'iif', 'lo', 'ipproto', 'udp', 'dport', '53', 'lookup', 'main']
    run([IP, 'link', 'set', 'lo', 'up'])
    win = on = None
    try:
        win = windows()
        on = On(ctl, scope, full)
        on.attach(True)
        on.become('core')
        state = on.state
        core = state['uid']
        assert ctl['route_issues'](state) == []
        assert ctl['route_get']('1.1.1.1', 65534) == (('xq-tun', '20260'), None)
        assert ctl['route_get'](WIN, 65534) == (('test-wan', 'main'), None)
        for proto in ('udp', 'tcp'):
            assert ctl['route_get'](WIN, 65534, 'ipproto', proto, 'dport', '53') == (('xq-tun', '20260'), None)
        assert ctl['route_get'](WIN, core, 'ipproto', 'tcp', 'dport', '4066') == (('test-wan', 'main'), None)
        assert ctl['path_issues'](state) == []

        # A foreign rule ahead of ours, sending traffic out of test-wan by table 100 while every rule
        # and route of ours is untouched.
        run([IP, '-4', 'route', 'add', 'default', 'dev', 'test-wan', 'table', '100'])
        run([IP, '-4', 'rule', 'add', 'pref', '100', 'lookup', '100'])
        try:
            assert ctl['route_issues'](state) == []
            assert ctl['route_get']('1.1.1.1', 65534) == (('test-wan', '100'), None)
            assert ctl['path_issues'](state) == [
                '内核选路不符：UID 65534 到公网 1.1.1.1，实际走 test-wan（表 100），应走 xq-tun（表 20260）' + suffix,
                f'内核选路不符：UID 65534 到 {WIN} 的 UDP 53（DNS），实际走 test-wan（表 100），应走 xq-tun（表 20260）' + suffix,
                f'内核选路不符：UID 65534 到 {WIN} 的 TCP 53（DNS），实际走 test-wan（表 100），应走 xq-tun（表 20260）' + suffix,
                f'内核选路不符：UID 65534 到 Windows 宿主 {WIN}（私网直连），实际走 test-wan（表 100），应走 test-wan（表 main）' + suffix,
                f'内核选路不符：核心 UID {core} 到 Karing {WIN}:4066，实际走 test-wan（表 100），应走 test-wan（表 main）' + suffix,
            ]
        finally:
            run([IP, '-4', 'rule', 'del', 'pref', '100', 'lookup', '100'], check=False)
            run([IP, '-4', 'route', 'del', 'default', 'dev', 'test-wan', 'table', '100'], check=False)
        assert ctl['path_issues'](state) == []

        # A UDP-only DNS hijacking rule ahead of 18388: UDP 53 to the gateway escapes to main while
        # TCP 53 and every other probe stay on their expected paths.
        run([IP, '-4', 'rule', 'add', *dns_hijack])
        try:
            assert ctl['route_issues'](state) == []
            assert ctl['route_get'](WIN, 65534, 'ipproto', 'udp', 'dport', '53') == (('test-wan', 'main'), None)
            assert ctl['route_get'](WIN, 65534, 'ipproto', 'tcp', 'dport', '53') == (('xq-tun', '20260'), None)
            assert ctl['path_issues'](state) == [
                f'内核选路不符：UID 65534 到 {WIN} 的 UDP 53（DNS），实际走 test-wan（表 main），应走 xq-tun（表 20260）' + suffix
            ]
        finally:
            run([IP, '-4', 'rule', 'del', *dns_hijack], check=False)
        assert ctl['path_issues'](state) == []

        # Rules breaking the core UID's path to Karing: unreachable (lookup fails) and diverted into
        # table 20260 (wrong device and table), while UID 65534's paths stay right.
        core_unreachable = ['pref', '300', 'uidrange', f'{core}-{core}', 'unreachable']
        run([IP, '-4', 'rule', 'add', *core_unreachable])
        try:
            assert ctl['route_issues'](state) == []
            found, failure = ctl['route_get'](WIN, core, 'ipproto', 'tcp', 'dport', '4066')
            assert found is None and failure, (found, failure)
            assert ctl['path_issues'](state) == [f'内核选路无法核实：核心 UID {core} 到 Karing {WIN}:4066（{failure}）']
        finally:
            run([IP, '-4', 'rule', 'del', *core_unreachable], check=False)
        assert ctl['path_issues'](state) == []

        core_diverted = ['pref', '300', 'uidrange', f'{core}-{core}', 'lookup', '20260']
        run([IP, '-4', 'rule', 'add', *core_diverted])
        try:
            assert ctl['route_issues'](state) == []
            assert ctl['route_get'](WIN, core, 'ipproto', 'tcp', 'dport', '4066') == (('xq-tun', '20260'), None)
            assert ctl['path_issues'](state) == [
                f'内核选路不符：核心 UID {core} 到 Karing {WIN}:4066，实际走 xq-tun（表 20260），应走 test-wan（表 main）' + suffix
            ]
        finally:
            run([IP, '-4', 'rule', 'del', *core_diverted], check=False)
        assert ctl['path_issues'](state) == []

        print('PASS: in the realistic topology with the TUN up and routed, route_get() and path_issues() confirm '
              'public IPv4, UDP/TCP 53 to the gateway, Windows direct and the core UID to Karing ([]); while '
              'route_issues() stays empty, path_issues() flags a foreign rule ahead of ours (table 100), a UDP-only '
              'DNS hijack ahead of 18388 (leaving TCP 53 unaffected), and rules making the core UID\'s path to Karing '
              'unreachable or diverting it into xq-tun, returning [] once each is removed', flush=True)
    finally:
        if on is not None:
            on.close()
        if win is not None:
            win.close()
        forget(('--zone', '20262'), ('--mark', f'{ctl["DNS_MARK"]:#x}/{ctl["DNS_MARK"]:#x}'),
               ('--mark', f'{ctl["CORE_MARK"]:#x}/{ctl["CORE_MARK"]:#x}'))
    fresh()


def windows_initiated(ctl, scope, full):
    """Decision 3 against the real kernel, in the realistic topology: the Windows host opens a
    connection to a service of this WSL (an application's, on WSL_IP) while ON, with the TUN and
    with it gone, reverse-path filtering loose (as WSL has it) and strict: data both ways, closed
    by either side first with nobody left in LAST_ACK and no retransmission, a UDP exchange and an
    ICMP echo, and no reject. The service's packets take the private-range accept of its socket,
    what the kernel sends for it without one (the last ACK of a TIME_WAIT, the echo reply) the
    socketless one. The kernel's reverse-path check of what comes from the Windows host resolves
    by main through the private-range rules, so strict passes, and status reports strict only for
    a Windows host outside LAN_V4. Controls: without the socketless private-range accept the
    Windows host stays in LAST_ACK, retransmitting its FIN, once the service has closed first;
    without the private-range rules the service's SYN-ACK goes into the TUN, and with the TUN gone
    the Windows host's SYN fails the reverse-path check."""
    bit, dns = ctl['CORE_MARK'], ctl['DNS_MARK']
    strict = 'test-wan 的反向路径过滤为严格模式（rp_filter=1），会丢弃 Karing 的回包'
    run([IP, 'link', 'set', 'lo', 'up'])
    win = on = rp_before = None
    children = []

    def filtering(every, wan):
        set_sysctl('ipv4/conf/all/rp_filter', every)
        set_sysctl('ipv4/conf/test-wan/rp_filter', wan)

    def syn_ack(packet):
        fields = tcp_fields(packet)
        return (fields is not None and packet[16:20] == socket.inet_aton(WIN) and fields[0] == 8000
                and fields[4] & 0x12 == 0x12)

    try:
        win = windows()
        rp_before = {name: sysctl(f'ipv4/conf/{name}/rp_filter') for name in ('all', 'test-wan')}
        on = On(ctl, scope, full)
        service = started(SERVICE, on.app, 8000, WSL_IP, 'service')
        children.append(service)
        for present, (every, wan) in ((True, ('2', '0')), (False, ('2', '0')), (True, ('1', '1')), (False, ('1', '1'))):
            on.attach(present)
            filtering(every, wan)
            where = ('with the TUN' if present else 'with the TUN gone') + (', strict' if every == '1' else ', loose')
            assert route_get_input(WSL_IP, source=WIN, iif='test-wan')[0] == 0, where
            assert ctl['rp_filter_issue']('test-wan', WIN) is None, where
            assert ctl['rp_filter_issue']('test-wan', HOST) == (strict if every == '1' else None), where
            rejects = reject_hits()
            for first in ('client', 'server'):
                got = win.ask(op='tcp', to=WSL_IP, port=8000, first=first)
                assert got == {'reply': f'service@{WIN}:{first}', 'state': 7, 'retransmits': 0}, (where, first, got)
                assert read_line(service) == {'served': first}, where
            assert win.ask(op='udp', to=WSL_IP, port=8000) == {'reply': f'service@{WIN}:query'}, where
            assert win.ask(op='ping', to=WSL_IP) == {'replied': True}, where
            time.sleep(0.2)
            assert last_ack() == [] and reject_hits() == rejects, (where, last_ack(), reject_hits() - rejects)
            assert rule_hits('output', LAN_ACCEPT.format(on.guard_uid)) > 0, where
            assert rule_hits('output', SOCKETLESS_LAN) > 0, where
        print('PASS: the Windows host reaches a service of this WSL while ON, with the TUN and with it gone, '
              'reverse-path filtering loose and strict: TCP both ways closed by either side first (nobody in '
              'LAST_ACK, no retransmission), UDP and an ICMP echo, no reject; the service\'s socket takes the '
              'private-range accept, what the kernel sends without one the socketless one; strict is reported only '
              'for a Windows host outside LAN_V4', flush=True)

        filtering('2', '0')
        on.attach(True)
        load_guard(without_rule(on.guard(), SOCKETLESS_LAN))
        rejects = reject_hits()
        got = win.ask(op='tcp', to=WSL_IP, port=8000, first='server')
        assert (got['reply'], got['state']) == (f'service@{WIN}:server', 9) and got['retransmits'] > 0, got
        assert read_line(service) == {'served': 'server'} and reject_hits() > rejects
        load_guard(on.guard())
        for priority in range(18390, 18390 + len(LAN_V4)):
            run([IP, 'rule', 'del', 'pref', str(priority), *ctl['rule_words']('-4', priority)])
        on.tun.drain()
        got = win.ask(op='tcp', to=WSL_IP, port=8000, first='server', timeout=1)
        assert got['reply'] is None and [p for p in on.tun.packets(0.5) if syn_ack(p)], got
        on.tun.close()
        on.tun = None
        assert route_get_input(WSL_IP, source=WIN, iif='test-wan')[0] != 0
        assert win.ask(op='tcp', to=WSL_IP, port=8000, first='server', timeout=1)['reply'] is None
        print('PASS: controls: without the socketless private-range accept the Windows host stays in LAST_ACK '
              'retransmitting its FIN once the service has closed first; without the private-range rules the '
              'service\'s SYN-ACK goes into the TUN, and with the TUN gone the Windows host\'s SYN fails the '
              'reverse-path check', flush=True)
    finally:
        stopped(children)
        if rp_before is not None:
            filtering(rp_before['all'], rp_before['test-wan'])
        if on is not None:
            on.close()
        if win is not None:
            win.close()
        forget(('--zone', '20262'), ('--mark', f'{dns:#x}/{dns:#x}'), ('--mark', f'{bit:#x}/{bit:#x}'))
    fresh()


def docker_bridge(ctl, scope, full):
    """Decision 1 against the real kernel: a Docker-like bridge test-br (BRIDGE_NET) with two
    containers on it, each in a network namespace of its own behind a veth pair; IPv4 forwarding on
    (in this namespace alone); masquerade and a published port (WSL_IP:8080 to ct-a:80, from the
    Windows host and from this host, and 127.0.0.1:8081 as with userland-proxy=false, route_localnet
    on the bridge) in a table of the test's own, by nft, never iptables. While ON, with the TUN, with
    it gone, and with strict reverse-path filtering: the containers' traffic (DNS to a public resolver
    included) leaves masqueraded by the physical interface and never into the TUN; the published port
    works; the containers reach each other over the bridge (through the forward hook, with
    bridge-nf-call-iptables); their DNS to WSL's resolver on lo is answered there, not translated,
    while this host's own still is; this host reaches them directly; the guard has no forward chain.
    A container learns the path MTU of a 1280 uplink from this host's ICMP error, which only the
    socketless private-range accept lets out. A listener of the core UID is refused to them, an
    application's is not. lan_notes() names forwarding, and a bridge subnet outside LAN_V4, which
    this host's own traffic then reaches through the TUN. Controls: a forward chain with policy drop
    stops the containers on the bridge; without the socketless private-range accept the container
    never learns the path MTU; without the private-range rule of the bridge's subnet that ICMP error,
    and the WSL resolver's answer to a container, go into the TUN."""
    port, bit, dns = ctl['DNS_PORT'], ctl['CORE_MARK'], ctl['DNS_MARK']
    names = ('ipv4/ip_forward', 'ipv4/icmp_ratelimit', 'ipv4/conf/all/rp_filter')
    restore = {name: sysctl(name) for name in names}
    bridged = Path('/proc/sys/net/bridge/bridge-nf-call-iptables')
    forward = 'IPv4 转发已开启（例如 Docker）：容器和其他网络命名空间的流量与 DNS 不经代理（按设计）'
    # As Docker's rules do it: masquerade out of the bridge's subnet, a published port by DNAT from
    # outside and from this host, and 127.0.0.1 let out to the bridge (userland-proxy=false).
    nat = f'''table ip xq_netns_nat {{
  chain prerouting {{
    type nat hook prerouting priority dstnat; policy accept;
    iifname "test-wan" ip daddr {WSL_IP} tcp dport 8080 dnat to {CT_A}:80
  }}
  chain output {{
    type nat hook output priority -100; policy accept;
    ip daddr {WSL_IP} tcp dport 8080 dnat to {CT_A}:80
    ip daddr 127.0.0.1 tcp dport 8081 dnat to {CT_A}:80
  }}
  chain postrouting {{
    type nat hook postrouting priority srcnat; policy accept;
    ip saddr {BRIDGE_NET} oifname != "test-br" masquerade
    oifname "test-br" ip saddr 127.0.0.0/8 masquerade
  }}
}}
'''
    run([IP, 'link', 'set', 'lo', 'up'])
    run([IP, 'address', 'add', WSL_DNS + '/32', 'dev', 'lo'])
    win = on = None
    bridge, nodes, children = False, [], []

    def filtering(strict):
        set_sysctl('ipv4/conf/all/rp_filter', '1' if strict else '2')
        set_sysctl('ipv4/conf/test-wan/rp_filter', '1' if strict else '0')

    def frag_needed(packet):
        """This host's ICMP error 'fragmentation needed' to ct-a."""
        header = (packet[0] & 0x0f) * 4
        return (packet[9] == socket.IPPROTO_ICMP and packet[16:20] == socket.inet_aton(CT_A)
                and packet[header:header + 2] == b'\x03\x04')

    def resolver_answer(packet):
        """The WSL resolver's answer to ct-a."""
        return (packet[9] == socket.IPPROTO_UDP and packet[12:16] == socket.inet_aton(WSL_DNS)
                and packet[16:20] == socket.inet_aton(CT_A))

    try:
        win = windows()
        set_sysctl('ipv4/ip_forward', '1')
        set_sysctl('ipv4/icmp_ratelimit', '0')    # no ICMP error of ours is held back by its rate limit
        run([IP, 'link', 'add', 'test-br', 'type', 'bridge'])
        bridge = True
        set_sysctl('ipv6/conf/test-br/disable_ipv6', '1')
        run([IP, 'address', 'add', f'{BRIDGE_IP}/16', 'dev', 'test-br'])
        run([IP, 'link', 'set', 'test-br', 'up'])
        set_sysctl('ipv4/conf/test-br/route_localnet', '1')
        # br_netfilter hands bridged IPv4 to the inet hooks (forward: in and out the bridge) while this is
        # 1, its default; only read here, for a kernel where it would not be this namespace's own.
        hooked = bridged.exists() and bridged.read_text().strip() == '1'
        for name, address in (('ct-a', CT_A), ('ct-b', CT_B)):
            nodes.append(container(name, address))
        ct_a, ct_b = nodes
        run([NFT, '-f', '-'], data=nat)
        load_exits([], [('fwd_wan', f'ip saddr {BRIDGE_NET} oifname "test-wan"'),
                        ('fwd_tun', 'meta nfproto ipv4 oifname "xq-tun"'),
                        ('fwd_bridge', 'meta nfproto ipv4 iifname "test-br" oifname "test-br"')])
        on = On(ctl, scope, full)
        children.append(echo(on.core, '127.0.0.1', port, 'entry'))
        children.append(echo(0, WSL_DNS, 53, 'wsl-dns'))     # WSL's resolver on lo
        for present, strict in ((True, False), (False, False), (True, True)):
            on.attach(present)
            filtering(strict)
            where = ('with the TUN' if present else 'with the TUN gone') + (', strict' if strict else ', loose')
            final, counts = last_rule_hits(), counted('fwd_wan', 'fwd_tun', 'fwd_bridge')
            for to, target, label in ((PUBLIC, 9999, 'public'), (WIN, 4066, 'karing'), (PUBLIC, 53, 'public-dns')):
                assert ct_a.ask(op='udp', to=to, port=target) == {'reply': f'{label}@{WSL_IP}:query'}, (where, to, target)
                got = ct_a.ask(op='tcp', to=to, port=target, first='client')
                assert got == {'reply': f'{label}@{WSL_IP}:client', 'state': 7, 'retransmits': 0}, (where, to, got)
            assert ct_a.ask(op='udp', to=WSL_DNS, port=53) == {'reply': 'wsl-dns:query'}, where
            got = ct_a.ask(op='tcp', to=WSL_DNS, port=53, first='server')
            assert got == {'reply': 'wsl-dns:server', 'state': 7, 'retransmits': 0}, (where, got)
            got = win.ask(op='tcp', to=WSL_IP, port=8080, first='server')
            assert got == {'reply': f'ct-a@{WIN}:server', 'state': 7, 'retransmits': 0}, (where, got)
            assert ct_a.ask(op='udp', to=CT_B, port=80) == {'reply': f'ct-b@{CT_A}:query'}, where
            got = ct_a.ask(op='tcp', to=CT_B, port=80, first='client')
            assert got == {'reply': f'ct-b@{CT_A}:client', 'state': 7, 'retransmits': 0}, (where, got)
            for tcp in (False, True):
                assert probe(on.app, CT_A, 80, tcp=tcp)['reply'] == f'ct-a@{BRIDGE_IP}:query', (where, tcp)
            assert probe(on.app, WSL_IP, 8080, tcp=True)['reply'] == f'ct-a@{WSL_IP}:query', where
            assert probe(on.app, '127.0.0.1', 8081, tcp=True)['reply'] == f'ct-a@{BRIDGE_IP}:query', where
            expect(probe(on.app, WSL_DNS, source=WSL_DNS), 'entry', f'this host\'s own DNS {where}')
            wan, tun, bridging = counted('fwd_wan', 'fwd_tun', 'fwd_bridge')
            assert wan > counts[0] and tun == 0, (where, wan, tun)
            assert not hooked or bridging > counts[2], (where, bridging)
            assert last_rule_hits() == final, where
            assert run([CONNTRACK, '-L', '-f', 'ipv4', '--zone', '20262', '-s', CT_A]) == '', where
            assert chains() == {'dns_zone_output', 'core_mark', 'dns_nat_output', 'output'}, chains()
        print('PASS: while ON, with the TUN, with it gone and with strict reverse-path filtering, containers on a '
              'bridge reach the Windows host, Karing and public hosts (DNS included) masqueraded by the physical '
              'interface, never through the TUN; the published port works from the Windows host and from this '
              'host (127.0.0.1 with route_localnet included); the containers reach each other; their DNS to WSL\'s '
              'resolver is answered there, untranslated, while this host\'s own DNS goes to the entry; this host '
              'reaches them directly; the guard has no forward chain; nothing reaches the final reject', flush=True)

        filtering(False)
        on.attach(True)
        if hooked:
            ct_b.answered()
            run([NFT, '-f', '-'], data='table inet xq_netns_forward {\n  chain forward {\n'
                                       '    type filter hook forward priority -10; policy drop;\n  }\n}\n')
            try:
                assert ct_a.ask(op='udp', to=CT_B, port=80, timeout=1) == {'reply': None, 'errno': None}
                assert ct_b.answered() == []
            finally:
                run([NFT, 'delete', 'table', 'inet', 'xq_netns_forward'])
            assert ct_a.ask(op='udp', to=CT_B, port=80) == {'reply': f'ct-b@{CT_A}:query'}
            print('PASS: control: bridged IPv4 between the containers passes the inet forward hook '
                  '(bridge-nf-call-iptables=1): a forward chain with policy drop, as the guard had before, stops it',
                  flush=True)
        else:
            print('SKIPPED: bridged IPv4 does not pass the inet forward hook here (br_netfilter is not loaded, or '
                  'net.bridge.bridge-nf-call-iptables is not 1)', flush=True)

        # A 1280 uplink, as eth0 has under WSL: the container learns it from this host's ICMP error,
        # which has no socket and goes out by main only through the rule of the bridge's subnet.
        run([IP, 'link', 'set', 'test-wan', 'mtu', '1280'])
        load_guard(without_rule(on.guard(), SOCKETLESS_LAN))
        final = last_rule_hits()
        assert ct_a.ask(op='pmtu', to=PUBLIC, port=9999, size=1400) == {'mtu': 1500}
        assert last_rule_hits() > final, 'control: the ICMP error did not reach the final reject'
        load_guard(on.guard())
        run([IP, 'rule', 'del', 'pref', '18391', *ctl['rule_words']('-4', 18391)])
        on.tun.drain()
        assert ct_a.ask(op='pmtu', to=PUBLIC, port=9999, size=1400) == {'mtu': 1500}
        assert ct_a.ask(op='udp', to=WSL_DNS, port=53, timeout=1) == {'reply': None, 'errno': None}
        sent = on.tun.packets(0.5)
        assert [p for p in sent if frag_needed(p)] and [p for p in sent if resolver_answer(p)], sent
        on.routes()
        assert ct_a.ask(op='pmtu', to=PUBLIC, port=9999, size=1400) == {'mtu': 1280}
        run([IP, 'link', 'set', 'test-wan', 'mtu', '1500'])
        print('PASS: a container behind a 1280 uplink learns the path MTU from this host\'s ICMP error (socketless, '
              'to a private address); controls: without the socketless private-range accept it is rejected, '
              'without the rule of 172.16.0.0/12 it goes into the TUN, as does the WSL resolver\'s answer', flush=True)

        on.become('app')
        service = started(SERVICE, on.app, 8002, BRIDGE_IP, 'app-service')
        children.append(service)
        got = ct_a.ask(op='tcp', to=BRIDGE_IP, port=8002, first='client')
        assert got == {'reply': f'app-service@{CT_A}:client', 'state': 7, 'retransmits': 0}, got
        assert read_line(service) == {'served': 'client'}
        on.become('core')
        children.append(started(SERVICE, on.core, 8001, BRIDGE_IP, 'core-service'))
        rejected = rule_hits('output', CORE_REJECT.format(on.guard_uid))
        assert ct_a.ask(op='tcp', to=BRIDGE_IP, port=8001, first='client', timeout=1)['reply'] is None
        assert rule_hits('output', CORE_REJECT.format(on.guard_uid)) > rejected
        on.become('app')
        print('PASS: an application\'s service on the bridge address serves a container; one of the core UID is '
              'refused (its SYN-ACK at the core\'s socket reject)', flush=True)

        assert ctl['lan_notes'](on.state) == [forward], ctl['lan_notes'](on.state)
        run([IP, 'address', 'add', '100.64.0.1/24', 'dev', 'test-br'])
        subnet = '100.64.0.0/24（test-br）不在私网范围内：与它之间的回包和本机发起的连接会进入 TUN'
        assert ctl['lan_notes'](on.state) == [subnet, forward], ctl['lan_notes'](on.state)
        assert route_get('100.64.0.2', uid=on.app)[1]['dev'] == 'xq-tun'
        outside = f'Windows 宿主机 {HOST} 不在私网范围内：Windows 发起的连接的回包会进入 TUN、被拒绝'
        assert ctl['lan_notes'](dict(on.state, host=HOST)) == [outside, subnet, forward]
        run([IP, 'address', 'del', '100.64.0.1/24', 'dev', 'test-br'])
        print('PASS: status notes say that forwarding is on, and name a bridge subnet outside LAN_V4 (this host\'s '
              'own traffic to it does go into the TUN) and a Windows host outside it', flush=True)
    finally:
        stopped(children)
        if on is not None:
            on.close()
        for node in nodes:
            node.close()
        if bridge:
            run([IP, 'link', 'delete', 'test-br'], check=False)
        if win is not None:
            win.close()
        for family, table in (('inet', EXITS), ('ip', 'xq_netns_nat'), ('inet', 'xq_netns_forward')):
            run([NFT, 'delete', 'table', family, table], check=False)
        run([IP, 'address', 'del', WSL_DNS + '/32', 'dev', 'lo'], check=False)
        for name, value in restore.items():
            set_sysctl(name, value)
        forget(('--zone', '20262'), ('--mark', f'{dns:#x}/{dns:#x}'), ('--mark', f'{bit:#x}/{bit:#x}'))
    fresh()


def ipv6_lan(ctl, scope, full):
    """IPv6 on the physical interface (the realistic topology, IPv6 on this side as well): what the
    kernel sends itself as the interface comes up (router and neighbour solicitations, multicast
    listener reports) leaves by the socketless IPv6 private-range accept, nothing is rejected; an
    application reaches the Windows host by its link-local address and by a ULA (which only the
    IPv6 rule of fc00::/7 keeps in main), a public IPv6 address stays unreachable even with a
    default route; IPv6 DNS is refused, by routing (by the guard's DNS reject behind it, and by
    routing with the guard gone); the core's sockets are refused; nothing IPv6 goes into the TUN,
    whose own IPv6 status reports. Controls: without the IPv6 DNS rules the guard rejects that DNS;
    without the rule of fc00::/7 the ULA is unreachable; without the socketless accept the kernel's
    neighbour solicitation reaches the final reject; without the TUN's IPv6 drop the kernel's own
    IPv6 goes into the TUN."""
    run([IP, 'link', 'set', 'lo', 'up'])
    win = on = None
    tuns = []
    peers = (f'{WIN6}%test-wan', ULA_WIN)

    def settled():
        """This side's link-local address on test-wan once duplicate address detection has passed."""
        deadline = time.monotonic() + 5
        while True:
            listed = json.loads(run([IP, '-j', '-6', 'address', 'show', 'dev', 'test-wan']))
            local = [a['local'] for link in listed for a in link.get('addr_info', [])
                     if a.get('scope') == 'link' and not a.get('tentative') and not a.get('dadfailed')]
            if local or time.monotonic() > deadline:
                assert len(local) == 1, listed
                return local[0]
            time.sleep(0.1)

    def rejected(address, tcp):
        """What a reject of the guard leaves a probe: a datagram's send fails at once (EPERM); a TCP connect has
        no error within the probe's time, as its ICMPv6 error ends it only with the SYN's retransmission a
        second on (EACCES), or, to a link-local address (the socket bound to its link), never: the error comes
        in by lo and finds no socket. The reject's own counter tells."""
        return errno.EPERM if not tcp else None

    def unreachable(address, tcp):
        """The unreachable action of a rule."""
        return errno.ENETUNREACH

    def refused_dns(code, context):
        for tcp in (False, True):
            for address in peers:
                result = probe(on.app, address, tcp=tcp)
                assert (result['reply'], result.get('errno')) == (None, code(address, tcp)), \
                    (context, address, tcp, result)
        assert counted('dns6_wan') == (0,) and win.answered() == [], context

    try:
        on = On(ctl, scope, full)
        win = windows(ipv6=True, up=False)
        load_exits([('public6_wan', f'ip6 daddr {PUBLIC6} oifname "test-wan"'),
                    ('dns6_wan', 'meta nfproto ipv6 meta l4proto { tcp, udp } th dport 53 oifname "test-wan"')])
        on.become('app')
        bring_up(ipv6=True)
        deadline = time.monotonic() + 5
        while not rule_hits('output', SOCKETLESS_LAN6) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert rule_hits('output', SOCKETLESS_LAN6) > 0, 'the kernel\'s own IPv6 did not take the socketless accept'
        local = settled()
        assert reject_hits() == 0, reject_hits()
        print('PASS: as the physical interface comes up with IPv6, the kernel\'s own solicitations and reports leave '
              'by the socketless IPv6 private-range accept; nothing is rejected', flush=True)

        for tcp in (False, True):
            assert probe(on.app, peers[0], 9996, tcp=tcp)['reply'] == f'win6@{local}:query', tcp
            assert probe(on.app, ULA_WIN, 9996, tcp=tcp)['reply'] == f'win6@{ULA_WSL}:query', tcp
            result = probe(on.app, PUBLIC6, 9996, tcp=tcp)
            # Table 20260's unreachable route (EHOSTUNREACH), not a rule's unreachable action (ENETUNREACH).
            assert (result['reply'], result.get('errno')) == (None, errno.EHOSTUNREACH), (tcp, result)
        assert rule_hits('output', LAN6_ACCEPT.format(on.guard_uid)) > 0 and counted('public6_wan') == (0,)
        assert sorted(win.answered()) == ['win6'] * 4
        refused_dns(unreachable, 'IPv6 DNS')
        before = rule_hits('output', DNS_REJECT)
        for priority in (18388, 18389):
            run([IP, '-6', 'rule', 'del', 'pref', str(priority), *ctl['rule_words']('-6', priority)])
        refused_dns(rejected, 'control: IPv6 DNS without its rules')
        assert rule_hits('output', DNS_REJECT) >= before + 4
        on.routes()
        run([NFT, 'delete', 'table', 'inet', TABLE])
        refused_dns(unreachable, 'IPv6 DNS with the guard gone')
        on.become('app')
        run([IP, '-6', 'rule', 'del', 'pref', '18390', *ctl['rule_words']('-6', 18390)])
        for tcp in (False, True):
            result = probe(on.app, ULA_WIN, 9996, tcp=tcp)
            assert (result['reply'], result.get('errno')) == (None, errno.EHOSTUNREACH), ('control: no fc00::/7 rule', result)
        on.routes()
        load_guard(without_rule(on.guard(), SOCKETLESS_LAN6))
        final = last_rule_hits()
        probe(on.app, 'fd00:21::99', 9996)      # no such neighbour: the kernel solicits it
        assert last_rule_hits() > final, 'control: the neighbour solicitation did not reach the final reject'
        on.become('core')
        before = rule_hits('output', CORE_REJECT.format(on.guard_uid))
        for tcp in (False, True):
            for address in peers:
                result = probe(on.core, address, 9996, tcp=tcp)
                assert (result['reply'], result.get('errno')) == (None, rejected(address, tcp)), (address, tcp, result)
        assert rule_hits('output', CORE_REJECT.format(on.guard_uid)) >= before + 4 and win.answered() == []
        on.become('app')
        print('PASS: an application reaches the Windows host over IPv6 by its link-local address and by a ULA, a '
              'public IPv6 address stays unreachable with a default route in main; IPv6 DNS is refused by routing, '
              'with the guard gone as well; the core\'s sockets are refused; controls: without the IPv6 DNS rules '
              'the guard rejects that DNS, without the rule of fc00::/7 the ULA is unreachable, without the '
              'socketless accept a neighbour solicitation reaches the final reject', flush=True)

        assert ctl['tun_ipv6_issue']() is None
        tuns.append(Tun(address=ctl['TUN_ADDRESS'], up=True, ipv6=True))
        assert ctl['tun_ipv6_issue']() == '自有 TUN 的 IPv6 未关闭（内核会向它发送被 guard 丢弃的 IPv6 控制包）'
        deadline = time.monotonic() + 5
        while not rule_hits('output', TUN6_DROP) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert rule_hits('output', TUN6_DROP) > 0 and tuns[-1].packets(1, version=6) == []
        tuns.pop().close()
        load_guard(without_rule(on.guard(), TUN6_DROP))
        tuns.append(Tun(address=ctl['TUN_ADDRESS'], up=True, ipv6=True))
        sent = tuns[-1].packets(3, version=6)
        assert [p for p in sent if p[24] == 0xff], 'control: no IPv6 multicast of the kernel went into the TUN'
        tuns.pop().close()
        print('PASS: a TUN that comes up with IPv6 on gets nothing IPv6 (the guard drops what the kernel sends it), '
              'and status reports its IPv6; control: without that drop the kernel\'s own IPv6 goes into it', flush=True)
    finally:
        for tun in tuns:
            tun.close()
        if on is not None:
            on.close()
        if win is not None:
            win.close()
        run([NFT, 'delete', 'table', 'inet', EXITS], check=False)
        forget(('--mark', f'{ctl["CORE_MARK"]:#x}/{ctl["CORE_MARK"]:#x}'))
    fresh()


def source_route(ctl, scope, full):
    """The guard's source-route rejects against the real kernel, in the realistic topology with IPv6
    on, while ON with the TUN: a non-core datagram to a public address, source-routed by a private
    first hop (an IPv4 loose source route by the Windows host and by the LAN host and a strict one by
    the Windows host, sent by uid 0, since only CAP_NET_RAW may set them; an IPv6 segment routing
    header by the Windows host's ULA, sent by the application UID, since any process may), is routed
    to that hop by the private-range rules and refused at the reject of its kind, ahead of the
    private-range accepts: its send fails (EPERM), and none of it leaves by the physical interface.
    Control: without the source-route rejects the same datagrams leave by the physical interface,
    by the private-range accepts."""
    run([IP, 'link', 'set', 'lo', 'up'])
    win = on = None
    rejects = {'lsrr': 'ip option lsrr exists counter reject with icmpx admin-prohibited',
               'ssrr': 'ip option ssrr exists counter reject with icmpx admin-prohibited',
               'srh': 'exthdr rt exists counter reject with icmpx admin-prohibited'}
    cases = (('lsrr', PUBLIC, 9999, WIN), ('lsrr', PUBLIC, 9999, LAN_HOST), ('ssrr', PUBLIC, 9999, WIN),
             ('srh', PUBLIC6, 9996, ULA_WIN))
    exits = ('lsrr_wan', 'ssrr_wan', 'rt_wan')

    # uid 0 sends the IPv4 source routes: an application to the guard in both modes (as root the core is
    # CORE_UID; rootless the guard is NOBODY's), and allowed to set them on every kernel. An IPv6 routing
    # header needs no capability: the application UID sends it, as any process could. 2026-12-09 (item
    # 19): the application UID sends the IPv4 ones too. 6.18 (WSL) refuses it the option itself without
    # CAP_NET_RAW (EPERM from setsockopt, in a namespace without any nft as well); a kernel that lets it
    # set them (5.4 did, on the Docker host) must find its datagram refused at the guard's reject.
    def sender(kind):
        return on.app if kind == 'srh' else 0

    def sent(kind, destination, port, hop, uid=None):
        return json.loads(run([sys.executable, '-I', '-c', SOURCE_ROUTED,
                               str(sender(kind) if uid is None else uid), destination, str(port), hop, kind]))

    app_cases = (('lsrr', PUBLIC, 9999, WIN), ('ssrr', PUBLIC, 9999, WIN)) if full else ()
    option_refused = {}

    def accepted():
        """What the private-range accepts of sockets have let out since the guard was loaded: IPv4, IPv6."""
        return tuple(rule_hits('output', rule.format(on.guard_uid)) for rule in (LAN_ACCEPT, LAN6_ACCEPT))

    try:
        win = windows(ipv6=True)
        on = On(ctl, scope, full)
        load_exits([('lsrr_wan', 'ip option lsrr exists oifname "test-wan"'),
                    ('ssrr_wan', 'ip option ssrr exists oifname "test-wan"'),
                    ('rt_wan', 'exthdr rt exists oifname "test-wan"')])
        on.attach(True)
        lan = accepted()
        for kind, destination, port, hop in cases:
            assert route_get(hop, uid=sender(kind), family='-6' if ':' in hop else '-4')[1]['dev'] == 'test-wan', hop
            before = rule_hits('output', rejects[kind])
            result = sent(kind, destination, port, hop)
            assert (result['stage'], result['reply'], result.get('errno')) == ('send', None, errno.EPERM), \
                (kind, hop, result)
            assert rule_hits('output', rejects[kind]) == before + 1, (kind, hop)
        for kind, destination, port, hop in app_cases:
            before = rule_hits('output', rejects[kind])
            result = sent(kind, destination, port, hop, on.app)
            assert (result['reply'], result.get('errno')) == (None, errno.EPERM), ('application', kind, result)
            option_refused[kind] = result['stage'] == 'option'
            assert rule_hits('output', rejects[kind]) == before + (0 if option_refused[kind] else 1), ('application', kind)
        assert accepted() == lan and counted(*exits) == (0, 0, 0), (accepted(), lan, counted(*exits))
        assert win.answered() == []
        print('PASS: while ON, a non-core datagram to a public address source-routed by a private first hop '
              '(IPv4 loose source routes by the Windows host and by the LAN host and a strict one by the Windows '
              'host, from uid 0, which alone may set them; an IPv6 segment routing header by the Windows host\'s '
              'ULA, from the application UID) is refused at the guard\'s '
              'source-route reject of its kind (EPERM), ahead of the private-range accepts; none of it leaves by '
              'the physical interface', flush=True)
        if app_cases:
            print('PASS: the application UID\'s IPv4 loose and strict source routes by the Windows host: '
                  + ('this kernel refuses it the option itself (setsockopt EPERM without CAP_NET_RAW), nothing sent'
                     if all(option_refused.values()) else
                     'refused at the guard\'s source-route reject of its kind (EPERM on send)'
                     if not any(option_refused.values()) else f'mixed: option refused {option_refused}'), flush=True)

        guard = on.guard()
        for rule in rejects.values():
            guard = without_rule(guard, rule.replace('icmpx admin-prohibited', 'icmpx type admin-prohibited'))
        load_guard(guard)
        for kind, destination, port, hop in cases:
            result = sent(kind, destination, port, hop)
            assert result.get('errno') != errno.EPERM, ('control', kind, hop, result)
        assert all(counted(*exits)) and all(accepted()), (counted(*exits), accepted())
        print('PASS: control: without the source-route rejects the same datagrams leave by the physical interface, '
              'by the private-range accepts', flush=True)
        if app_cases:
            # Without the guard's rejects: a refused option is the kernel's own refusal, not the guard's.
            for kind, destination, port, hop in app_cases:
                before = counted(*exits)
                result = sent(kind, destination, port, hop, on.app)
                if option_refused[kind]:
                    assert (result['stage'], result.get('errno')) == ('option', errno.EPERM), ('control', kind, result)
                    assert counted(*exits) == before, ('control', kind)
                else:
                    assert result['stage'] == 'send' and result.get('errno') != errno.EPERM, ('control', kind, result)
                    assert counted(*exits) != before, ('control', kind)
            print('PASS: control: without the source-route rejects the application UID\'s IPv4 source routes '
                  + ('are still refused the option by the kernel (EPERM): the refusal is not the guard\'s'
                     if all(option_refused.values()) else 'leave by the physical interface'), flush=True)
    finally:
        if on is not None:
            on.close()
        if win is not None:
            win.close()
        run([NFT, 'delete', 'table', 'inet', EXITS], check=False)
    fresh()


def exercise(ctl):
    state = {'uid': CORE_UID, 'host': HOST, 'interface': 'test-wan', 'port': 4066}
    run([IP, 'link', 'set', 'lo', 'up'])
    run([IP, 'address', 'add', WSL_DNS + '/32', 'dev', 'lo'])
    children = []
    persistent = far = tun = None
    try:
        far = far_end('test-wan')
        set_sysctl('ipv6/conf/test-wan/disable_ipv6', '1')
        run([IP, 'link', 'set', 'test-wan', 'up'])
        tun = Tun(address='172.30.255.1/30', up=True, ipv6=False)
        run([IP, 'address', 'add', '198.18.0.2/24', 'dev', 'test-wan'])
        run([IP, 'route', 'add', 'default', 'dev', 'test-wan'])
        # This feature's rules and resident routes as ON adds them, and the TUN route attach adds.
        ctl['install_routes'](state)
        run([IP, 'route', 'replace', 'default', 'dev', 'xq-tun', 'table', '20260'])
        assert json.loads(run([IP, '-j', 'route', 'get', WSL_DNS]))[0]['dev'] == 'lo'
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
        # each to the core's socket reject (TCP by its ICMP error, UDP by the failed send), before the
        # final one.
        final, rejected = last_rule_hits(), rule_hits('output', CORE_REJECT.format(CORE_UID))
        for address, port, tcp, code in ((PUBLIC, 4066, True, errno.EHOSTUNREACH), (PUBLIC, 9999, False, errno.EPERM),
                                         (ELSEWHERE, 9999, False, errno.EPERM)):
            result = probe(CORE_UID, address, port, tcp=tcp)
            assert (result['reply'], result.get('errno')) == (None, code), (address, port, tcp, result)
        assert rule_hits('output', CORE_REJECT.format(CORE_UID)) >= rejected + 3, \
            'the core UID\'s probes past Karing did not reach the core\'s socket reject'
        assert last_rule_hits() == final, 'a probe of the core UID reached the final reject'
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
        tun.close()
        blocked_before = reject_hits()
        assert neighbours('test-wan', '203.0.113.10') == [], 'a neighbour entry before the probe'
        expect(probe(0, '203.0.113.10', 443, tcp=True, device='test-wan'), None,
               'TUN loss must not allow forced physical egress')
        assert reject_hits() > blocked_before, 'Physical egress probe did not hit the guard'
        # 2026-12-09 (item 20g): refused at the output hook, the SYN never reached neighbour resolution.
        assert neighbours('test-wan', '203.0.113.10') == [], 'the refused SYN left a neighbour entry'
        run([NFT, 'list', 'table', 'inet', TABLE])
        print('PASS: DNS listener/TUN loss preserves the independent fail-closed guard', flush=True)
        # Control: with the guard gone the same socket's SYN is sent, on-link, so the kernel first
        # solicits 203.0.113.10 on the physical interface: the entry the acceptance looks for.
        run([NFT, 'delete', 'table', 'inet', TABLE])
        probe(0, '203.0.113.10', 443, tcp=True, device='test-wan')
        found = neighbours('test-wan', '203.0.113.10')
        assert found, 'control: no neighbour entry without the guard'
        print('PASS: the guard\'s refusal of a SYN bound to the physical interface leaves no neighbour entry there; '
              f'control: without the guard the same SYN leaves one ({"/".join(found[0].get("state", [])) or "no state"})', flush=True)
    finally:
        if persistent is not None:
            persistent.close()
        for child in children:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=3)
        if tun is not None:
            tun.close()
        run([NFT, 'delete', 'table', 'inet', TABLE], check=False)
        ctl['remove_routes'](state)
        if far is not None:
            far.close()
        run([IP, 'address', 'del', WSL_DNS + '/32', 'dev', 'lo'], check=False)


if __name__ == '__main__':
    main()
