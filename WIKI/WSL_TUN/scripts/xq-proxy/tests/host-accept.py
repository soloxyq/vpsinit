#!/usr/bin/python3 -I
"""Read-only acceptance of the WSL-wide TUN proxy on the host, as an ordinary user.

    python3 -I -B tests/host-accept.py [--expect on|off] [--timeout 8]

What ON and OFF have to look like is in ../README.md (检查, 路由, 防直连规则) and in sections 8
and 9 of ../../WSL-从零复现指南.md. This script needs no root and changes nothing: the kernel and
systemd are only asked (ip route get/show, ip rule show, ip link show, systemctl show), ping and
the probes are ordinary sockets of the calling user, and no file is written. Every command is run
by absolute path with a fixed environment and a timeout, as the controller's run() does.

Each result is one line: PASS, FAIL or UNVERIFIED. UNVERIFIED means the check could not be
carried out (a tool missing, output that could not be parsed, no answer where no answer proves
nothing); it never stands in for a pass. Exit status: 0 all PASS, 1 any FAIL, 2 no FAIL but
some UNVERIFIED.
"""
import argparse
import errno
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'}
IP = '/usr/sbin/ip'
PING = '/usr/bin/ping'
SYSTEMCTL = '/usr/bin/systemctl'
BOOT_SERVICE = 'xq-proxy-boot.service'
BOOT_UNIT_PATH = '/etc/systemd/system/xq-proxy-boot.service'
BOOT_PROPS = ('LoadState', 'UnitFileState', 'FragmentPath', 'DropInPaths', 'NeedDaemonReload')
IPV6_UNREACHABLE_RE = re.compile(
    r'^RTNETLINK answers: (Network is unreachable|No route to host|Address family not supported(?: by protocol)?)$')
RUNTIME = Path('/run/xq-proxy-enabled')     # the controller's runtime ON marker
TUN = 'xq-tun'
TUN_IP = '172.30.255.1'
TABLE = '20260'
CORE_USER = 'xq-proxy'
KARING_PORT = 4066
NOBODY = 65534                              # stands for every UID other than the core's
RESERVED = frozenset(range(18388, 18396)) | frozenset(range(18400, 18403))
RESERVED_FAMILIES = {4: RESERVED, 6: frozenset(range(18388, 18393)) | {18402}}
LAN_V4 = tuple(ipaddress.IPv4Network(n) for n in (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16', '224.0.0.0/4',
    '255.255.255.255/32'))
PUBLIC_V4 = '1.1.1.1'
PUBLIC_V6 = '2606:4700:4700::1111'
TEST_NET = '203.0.113.1'                    # RFC 5737 TEST-NET-3: never routed, nobody answers
DNS_SERVER = ('8.8.8.8', 53)
EXIT_URL = 'https://icanhazip.com'
STUN_SERVERS = (('stun.cloudflare.com', 3478), ('stun.l.google.com', 19302))
STUN_COOKIE = 0x2112A442
# This file is scripts/xq-proxy/tests/host-accept.py; the checksums are WIKI/WSL_TUN/SHA256SUMS.
SUMS = Path(__file__).resolve().parents[3] / 'SHA256SUMS'
# What a socket gets when the guard rejects it, or the kernel finds no way out.
BLOCKED = frozenset((errno.ECONNREFUSED, errno.EPERM, errno.EACCES, errno.ENETUNREACH,
                     errno.EHOSTUNREACH))
SO_BINDTODEVICE = getattr(socket, 'SO_BINDTODEVICE', 25)
IP_UNICAST_IF = getattr(socket, 'IP_UNICAST_IF', 50)
PASS, FAIL, UNVERIFIED = 'PASS', 'FAIL', 'UNVERIFIED'


class Unverified(Exception):
    """The check could not be carried out; the message says why."""


class Ctx:
    def __init__(self, timeout=8.0, https_url='', direct_url=''):
        self.timeout, self.https_url, self.direct_url = timeout, https_url, direct_url
        self.exit_ip = None           # set by the HTTPS check, compared by the UDP check
        self._gateway = None

    def gateway(self):
        """(address, device) of the main table's physical IPv4 default route: the Windows host."""
        if self._gateway is None:
            routes = [entry for entry in ip_json([IP, '-N', '-j', '-4', 'route', 'show', 'table', 'main', 'default'])
                      if isinstance(entry, dict) and entry.get('gateway') and entry.get('dev') and entry.get('dev') != TUN]
            if not routes:
                raise Unverified('主表没有带网关的物理 IPv4 默认路由')
            best = min(routes, key=lambda entry: entry.get('metric', 0))
            self._gateway = best['gateway'], best['dev']
        return self._gateway


# ---- the only functions that touch the system; the tests replace them ----

def run(args, timeout=10):
    # Nothing of the caller's reaches a command: not its PATH, locale, directory or descriptors.
    return subprocess.run(args, text=True, capture_output=True, timeout=timeout, cwd='/',
                          env=ENV, close_fds=True, stdin=subprocess.DEVNULL)


def resolve(host, port, family, kind, timeout):
    # getaddrinfo() has no timeout of its own: run it in a daemon thread that cannot hold up exit.
    box = []

    def work():
        try:
            box.append((True, socket.getaddrinfo(host, port, family, kind)))
        except Exception as ex:
            box.append((False, ex))

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    if not box:
        raise TimeoutError(f'超过 {timeout:g} 秒没有结果')
    if not box[0][0]:
        raise box[0][1]
    return box[0][1]


def udp_exchange(addr, payload, timeout):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(timeout)
        s.connect(addr)
        s.send(payload)
        return s.recv(4096)


def tcp_dns(addr, payload, timeout):
    with socket.create_connection(addr, timeout=timeout) as s, s.makefile('rb') as f:
        s.sendall(struct.pack('!H', len(payload)) + payload)
        size = struct.unpack('!H', f.read(2).rjust(2, b'\0'))[0]
        reply = f.read(size)
    if not size or len(reply) != size:
        raise ConnectionError('TCP 应答被截断')
    return reply


def bind_device(s, dev):
    try:
        s.setsockopt(socket.SOL_SOCKET, SO_BINDTODEVICE, dev.encode())
        return 'SO_BINDTODEVICE'
    except OSError as first:
        try:
            # The ifindex in network byte order: the kernel reads these four bytes.
            s.setsockopt(socket.IPPROTO_IP, IP_UNICAST_IF,
                         struct.pack('!I', socket.if_nametoindex(dev)))
            return 'IP_UNICAST_IF'
        except OSError as second:
            raise Unverified(f'SO_BINDTODEVICE（{describe(first)}）和 IP_UNICAST_IF'
                             f'（{describe(second)}）都不可用') from None


def tcp_connect(family, addr, timeout, dev=None):
    """(how the socket was tied to dev, None if it connected else the error, local IP if connected)."""
    with socket.socket(family, socket.SOCK_STREAM) as s:
        method = bind_device(s, dev) if dev else None
        s.settimeout(timeout)
        try:
            s.connect(addr)
        except OSError as ex:
            return method, ex, None
        return method, None, s.getsockname()[0]


def udp_bound_send(addr, dev, timeout):
    """(how the socket was tied to dev, None if send succeeded else the error, local IP)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        method = bind_device(s, dev)
        s.settimeout(timeout)
        local = None
        try:
            s.connect(addr)
            local = s.getsockname()[0]
            s.send(b'\0')
        except OSError as ex:
            return method, ex, local
        return method, None, local


def fetch(url, timeout):
    """(status, body) with no proxy: the caller's *_proxy variables must not decide the path."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(url, headers={'User-Agent': 'xq-host-accept'})
    with opener.open(request, timeout=timeout) as response:
        return response.status, response.read(4096)


# ---- parsing and judging ----

def describe(ex):
    if isinstance(ex, urllib.error.HTTPError):
        return f'HTTP {ex.code}'
    if isinstance(ex, urllib.error.URLError):
        return describe(ex.reason) if isinstance(ex.reason, BaseException) else str(ex.reason)
    if isinstance(ex, socket.gaierror):
        return f'解析失败：{ex.strerror}'
    if isinstance(ex, OSError) and ex.errno:
        return f'{errno.errorcode.get(ex.errno, ex.errno)} {ex.strerror}'
    if isinstance(ex, TimeoutError):
        return str(ex) or '超时'
    return f'{type(ex).__name__}: {ex}'


def is_private(address):
    return any(ipaddress.IPv4Address(address) in net for net in LAN_V4)


def command(args, timeout=10):
    try:
        return run(args, timeout)
    except FileNotFoundError:
        raise Unverified(f'找不到 {args[0]}') from None
    except subprocess.TimeoutExpired:
        raise Unverified(f'{" ".join(args)} 超过 {timeout} 秒没有结束') from None
    except OSError as ex:
        raise Unverified(f'无法执行 {args[0]}：{describe(ex)}') from None


def ip_json(args):
    r = command(args)
    what = ' '.join(args[1:])
    if r.returncode:
        raise Unverified(f'{what} 失败：{r.stderr.strip()}')
    try:
        data = json.loads(r.stdout or '[]')
    except ValueError:
        data = None
    if not isinstance(data, list):
        raise Unverified(f'无法解析 {what} 的输出')
    return data


def route_get(dst, uid, family=4, proto=None, dport=None):
    """(the route, '') or (None, the kernel's error) for a socket of uid sending to dst."""
    args = [IP, '-N', '-j', f'-{family}', 'route', 'get', dst]
    args += ['ipproto', proto, 'dport', str(dport)] if proto else []
    r = command(args + ['uid', str(uid)])
    if r.returncode:
        return None, r.stderr.strip() or f'exit {r.returncode}'
    try:
        data = json.loads(r.stdout)
    except ValueError:
        data = None
    if not (isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict)):
        raise Unverified(f'无法解析 ip route get {dst} 的输出：{r.stdout.strip()[:80]}')
    return data[0], ''


def describe_route(entry):
    # A route of the main table comes without a table key; -N would show it as 254. A non-unicast
    # result (local, broadcast...) carries a type, numeric under -N.
    table = str(entry.get('table', 'main'))
    text = f'dev {entry.get("dev")} table {"main" if table in ("254", "main") else table}'
    kind = str(entry.get('type', '1'))
    return text if kind in ('1', 'unicast') else f'{text} type {kind}'


def route_line(label, dst, uid, dev, table, **how):
    """One PASS/FAIL line: does the kernel send uid's traffic to dst out of dev, by table?"""
    entry, error = route_get(dst, uid, **how)
    want = f'dev {dev} table {table}'
    if entry is None:
        return FAIL, label, f'路由查询失败：{error}；预期 {want}'
    got = describe_route(entry)
    return (PASS, label, got) if got == want else (FAIL, label, f'{got}；预期 {want}')


def dns_query(name, qid):
    labels = b''.join(bytes([len(p)]) + p.encode('ascii') for p in name.split('.'))
    return struct.pack('!6H', qid, 0x0100, 1, 0, 0, 0) + labels + b'\0' + struct.pack('!HH', 1, 1)


def skip_name(packet, offset):
    while True:
        if offset >= len(packet):
            raise ValueError('名字被截断')
        size = packet[offset]
        if size & 0xC0 == 0xC0:       # a compression pointer ends the name
            return offset + 2
        if size & 0xC0:
            raise ValueError('名字标签无效')
        offset += 1 + size
        if not size:
            return offset


def dns_answer_ipv4(packet, qid):
    """The A addresses of the reply to query qid; ValueError when it is not a usable answer."""
    if len(packet) < 12:
        raise ValueError('应答不足 12 字节')
    rid, flags, qdcount, ancount = struct.unpack('!4H', packet[:8])
    if rid != qid or not flags & 0x8000:
        raise ValueError('不是这次查询的应答')
    if flags & 0xF:
        raise ValueError(f'RCODE {flags & 0xF}')
    offset, addresses = 12, []
    for _ in range(qdcount):
        offset = skip_name(packet, offset) + 4
    for _ in range(ancount):
        offset = skip_name(packet, offset) + 10
        if offset > len(packet):
            raise ValueError('应答被截断')
        rtype, rclass, _, size = struct.unpack('!HHIH', packet[offset - 10:offset])
        if offset + size > len(packet):
            raise ValueError('应答被截断')
        if rtype == 1 and rclass == 1 and size == 4:
            addresses.append(str(ipaddress.IPv4Address(packet[offset:offset + 4])))
        offset += size
    if not addresses:
        raise ValueError('应答中没有 A 记录')
    return addresses


def stun_mapped_ipv4(packet, txid):
    """XOR-MAPPED-ADDRESS (else MAPPED-ADDRESS) of a Binding success response (RFC 5389)."""
    if len(packet) < 20:
        raise ValueError('STUN 应答不足 20 字节')
    kind, length, cookie, rid = struct.unpack('!HHI12s', packet[:20])
    if kind != 0x0101 or cookie != STUN_COOKIE or rid != txid or len(packet) < 20 + length:
        raise ValueError('不是这次 Binding 请求的成功应答')
    found, offset, end = {}, 20, 20 + length
    while offset + 4 <= end:
        attr, size = struct.unpack('!HH', packet[offset:offset + 4])
        if offset + 4 + size > end:
            break
        value = packet[offset + 4:offset + 4 + size]
        if attr in (0x0001, 0x0020) and len(value) == 8 and value[1] == 1:     # IPv4 only
            address = int.from_bytes(value[4:8], 'big') ^ (STUN_COOKIE if attr == 0x0020 else 0)
            found.setdefault(attr, str(ipaddress.IPv4Address(address)))
        offset += 4 + ((size + 3) & ~3)
    if not found:
        raise ValueError('STUN 应答中没有 IPv4 映射地址')
    return found.get(0x0020) or found[0x0001]


def stun_query(host, port, timeout):
    address = resolve(host, port, socket.AF_INET, socket.SOCK_DGRAM, timeout)[0][4]
    txid = secrets.token_bytes(12)
    request = struct.pack('!HHI12s', 0x0001, 0, STUN_COOKIE, txid)
    return stun_mapped_ipv4(udp_exchange(address, request, timeout), txid)


def ping(dst, count):
    """(replies from dst, ping's summary line, its whole output)."""
    r = command([PING, '-n', '-c', str(count), '-W', '2', dst], timeout=count * 2 + 5)
    text = (r.stdout + r.stderr).strip()
    if 'ping: socket:' in text:       # ping could not even open its socket: nothing was sent
        raise Unverified(f'ping 无法打开 socket：{text.splitlines()[-1]}')
    lines = text.splitlines() or [f'exit {r.returncode}']
    replies = len(re.findall(rf'bytes from {re.escape(dst)}\b', text))
    return replies, next((l for l in lines if 'transmitted' in l), lines[-1]).strip(), text


def load_sums(path):
    sums = {}
    for line in Path(path).read_text(encoding='utf-8').splitlines():
        match = re.fullmatch(r'([0-9a-f]{64}) [ *](.+)', line.rstrip('\r'))
        if match:
            sums[match.group(2)] = match.group(1)
    return sums


def deployed_files():
    """(installed file, its name under scripts/xq-proxy/ in the repository)."""
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    return ((Path('/usr/local/sbin/xq-proxyctl'), 'xq-proxyctl'),
            (Path('/etc/systemd/system/xq-proxy.service'), 'xq-proxy.service'),
            (Path('/etc/systemd/system/xq-proxy-boot.service'), 'xq-proxy-boot.service'),
            (home / '.config/xq/proxy.bash', 'proxy.bash'))


# ---- the checks: each yields (status, label, detail) lines ----

def check_kernel_path(ctx):
    gateway, dev = ctx.gateway()
    yield route_line(f'内核路由 UID {NOBODY} → {PUBLIC_V4}', PUBLIC_V4, NOBODY, TUN, TABLE)
    label = f'内核路由 UID {NOBODY} → 网关 {gateway}（私网直连）'
    if is_private(gateway):
        yield route_line(label, gateway, NOBODY, dev, 'main')
    else:
        yield UNVERIFIED, label, '网关不在私网范围内，私网直连不适用'
    for proto in ('udp', 'tcp'):
        yield route_line(f'内核路由 UID {NOBODY} → 网关 {gateway} {proto}/53（DNS 进 TUN）',
                         gateway, NOBODY, TUN, TABLE, proto=proto, dport=53)
    try:
        core = pwd.getpwnam(CORE_USER).pw_uid
    except KeyError:
        raise Unverified(f'没有 {CORE_USER} 账号，无法查核心到 Karing 的路由') from None
    yield route_line(f'内核路由 核心 UID {core} → 网关 {gateway} tcp/{KARING_PORT}',
                     gateway, core, dev, 'main', proto='tcp', dport=KARING_PORT)


def check_ipv6(ctx):
    label = f'IPv6 公网路由 UID {NOBODY} → {PUBLIC_V6}'
    try:
        entry, error = route_get(PUBLIC_V6, NOBODY, family=6)
    except Unverified as ex:
        yield UNVERIFIED, label, str(ex)
    else:
        if entry is None:
            if IPV6_UNREACHABLE_RE.match(error):
                yield PASS, label, f'不可达：{error}'
            else:
                yield UNVERIFIED, label, f'路由查询无法核实：{error}'
        elif str(entry.get('type', '1')) in ('6', '7', '8', 'blackhole', 'unreachable', 'prohibit'):
            yield PASS, label, describe_route(entry)
        else:
            yield FAIL, label, f'可路由：{describe_route(entry)}'
    label = f'IPv6 公网 TCP [{PUBLIC_V6}]:443'
    try:
        _, error, _ = tcp_connect(socket.AF_INET6, (PUBLIC_V6, 443), ctx.timeout)
    except OSError as ex:            # no IPv6 socket at all: nothing leaves over IPv6 either
        error = ex
    if error is None:
        yield FAIL, label, '连接成功（公网 IPv6 未被阻断）'
    elif getattr(error, 'errno', None) in BLOCKED | {errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL}:
        yield PASS, label, f'本地阻断：{describe(error)}'
    else:
        yield FAIL, label, f'连接未被本地阻断：{describe(error)}'


def check_resolver(ctx):
    try:
        infos = resolve('example.com', 443, socket.AF_UNSPEC, socket.SOCK_STREAM, ctx.timeout)
    except OSError as ex:            # gaierror and TimeoutError are both OSErrors
        yield FAIL, 'getaddrinfo example.com', describe(ex)
        return
    yield PASS, 'getaddrinfo example.com', '、'.join(list(dict.fromkeys(i[4][0] for i in infos))[:4])


def check_dns_takeover(ctx):
    # Under ON every non-core UID's IPv4 :53 is DNAT'ed to the core's 127.0.0.1:40 (or would enter
    # the TUN); :53 leaving any other way is rejected by the guard. So the answer "from 8.8.8.8"
    # can only have come through the proxy, and no answer means the takeover is broken.
    for name, exchange in (('UDP', udp_exchange), ('TCP', tcp_dns)):
        qid = secrets.randbelow(0x10000)
        label = f'DNS 接管 {name} {DNS_SERVER[0]}:53 example.com A'
        try:
            reply = exchange(DNS_SERVER, dns_query('example.com', qid), ctx.timeout)
            yield PASS, label, '应答 ' + '、'.join(dns_answer_ipv4(reply, qid)[:4])
        except ValueError as ex:
            yield FAIL, label, f'应答无效：{ex}'
        except OSError as ex:
            yield FAIL, label, f'没有应答：{describe(ex)}'


def check_anti_leak(ctx):
    # A socket tied to the physical device skips table 20260's TUN route and blackhole (falling back
    # to on-link lookup on that device); only the per-UID output guard stops it synchronously. With
    # the guard gone, TCP on-link ARP times out after ~3s while UDP send() succeeds immediately, so
    # testing both TCP (reject vs timeout/connect) and UDP (synchronous EPERM vs sent) catches both.
    _, dev = ctx.gateway()
    label = f'防直连 绑定 {dev} 的 TCP → {PUBLIC_V4}:443'
    started = time.monotonic()
    method, error, local = tcp_connect(socket.AF_INET, (PUBLIC_V4, 443), ctx.timeout, dev=dev)
    took = time.monotonic() - started
    if error is None and local == TUN_IP and method == 'IP_UNICAST_IF':
        yield UNVERIFIED, label, f'经 IP_UNICAST_IF 连接成功（源地址 {local}），未绕过 TUN'
    elif error is None:
        yield FAIL, label, f'{method} 连接成功（源地址 {local}）：绕过 TUN 直连公网（泄漏）'
    elif isinstance(error, TimeoutError):
        yield FAIL, label, f'{method} 连接超时（{took:.1f}s）：数据包未被本地防直连规则立即拒绝'
    elif error.errno in BLOCKED:
        yield PASS, label, f'{method}：{describe(error)}（{took:.1f}s）'
    else:
        yield UNVERIFIED, label, f'{method}：意外的错误 {describe(error)}'
    udp_label = f'防直连 绑定 {dev} 的 UDP → {TEST_NET}:443'
    method, error, local = udp_bound_send((TEST_NET, 443), dev, ctx.timeout)
    if error is None and local == TUN_IP:
        yield UNVERIFIED, udp_label, f'经 {method} 发送成功，但源地址仍是 {local}'
    elif error is None:
        yield FAIL, udp_label, f'{method} 发送成功（源地址 {local}）：防直连规则缺失，绑定网卡的包已发出'
    elif getattr(error, 'errno', None) in BLOCKED:
        yield PASS, udp_label, f'{method}：{describe(error)}'
    else:
        yield UNVERIFIED, udp_label, f'{method}：意外的错误 {describe(error)}'


def check_icmp_public(ctx):
    label = f'公网 ICMP ping {TEST_NET}（TEST-NET-3）'
    replies, summary, _ = ping(TEST_NET, 2)
    if replies:
        yield FAIL, label, (f'收到 {replies} 个回应：该地址不可路由，回应是伪造的（核心配置缺少 ICMP '
                            'reject 规则时，gVisor 协议栈会自己回 echo reply）')
    else:
        yield PASS, label, f'没有回应（{summary}）'


def check_private_ping(ctx):
    gateway, _ = ctx.gateway()
    label = f'私网直连 ping 网关 {gateway}'
    if not is_private(gateway):
        raise Unverified('网关不在私网范围内，私网直连不适用')
    replies, summary, text = ping(gateway, 1)
    rejected = re.search(r'^.*(Packet filtered|Unreachable|not permitted|prohibited).*$', text, re.I | re.M)
    if replies:
        yield PASS, label, summary
    elif rejected:
        yield FAIL, label, f'被拒绝：{rejected.group(0).strip()}'
    else:
        yield UNVERIFIED, label, f'没有回应（{summary}；可能是 Windows 防火墙，不算失败）'


def check_https(ctx):
    label = f'HTTPS {ctx.https_url}'
    try:
        status, _ = fetch(ctx.https_url, ctx.timeout)
        yield (PASS if status in (200, 204) else FAIL), label, f'HTTP {status}'
    except (OSError, ValueError) as ex:
        yield FAIL, label, describe(ex)
    try:
        _, body = fetch(EXIT_URL, ctx.timeout)
        ctx.exit_ip = str(ipaddress.IPv4Address(body.decode('ascii', 'replace').strip()))
        yield PASS, 'HTTPS 出口 IPv4', f'{ctx.exit_ip}（{EXIT_URL}）'
    except (OSError, ValueError) as ex:
        yield UNVERIFIED, 'HTTPS 出口 IPv4', f'{EXIT_URL} 没有给出 IPv4：{describe(ex)}'


def check_udp(ctx):
    errors = []
    for host, port in STUN_SERVERS:
        try:
            mapped = stun_query(host, port, ctx.timeout)
        except (OSError, ValueError) as ex:
            errors.append(f'{host}：{describe(ex)}')
            continue
        label = f'UDP STUN {host}:{port}'
        if ctx.exit_ip is None:
            yield UNVERIFIED, label, f'映射 {mapped}，没有 HTTPS 出口可比较'
        elif mapped == ctx.exit_ip:
            yield PASS, label, f'映射 {mapped}，与 HTTPS 出口相同'
        else:
            yield FAIL, label, (f'映射 {mapped} 与 HTTPS 出口 {ctx.exit_ip} 不同：UDP 经别的路径离开'
                                '（所选线路本就分开 TCP/UDP 出口时除外，需人工核对）')
        return
    yield UNVERIFIED, 'UDP STUN', '没有应答：' + '；'.join(errors)


def check_fingerprint(ctx):
    try:
        sums = load_sums(SUMS)
    except (OSError, ValueError) as ex:
        raise Unverified(f'读不到 {SUMS}：{describe(ex)}') from None
    for path, name in deployed_files():
        key, label = f'scripts/xq-proxy/{name}', f'部署指纹 {path}'
        try:
            got = hashlib.sha256(path.read_bytes()).hexdigest()
        except FileNotFoundError:
            yield FAIL, label, '文件不存在'
            continue
        except OSError as ex:
            yield UNVERIFIED, label, f'读不到：{describe(ex)}'
            continue
        want = sums.get(key)
        if want is None:
            yield UNVERIFIED, label, f'本机 {got[:12]}，SHA256SUMS 中没有 {key}'
        elif got == want:
            yield PASS, label, f'{got[:12]}（= {key}）'
        else:
            yield FAIL, label, f'本机 {got[:12]} ≠ 仓库 {key} {want[:12]}'


def check_off_residue(ctx):
    links = [e.get('ifname') for e in ip_json([IP, '-N', '-j', 'link', 'show']) if isinstance(e, dict)]
    yield (FAIL, f'OFF 无 {TUN}', '接口仍存在') if TUN in links else (PASS, f'OFF 无 {TUN}', '接口不存在')
    for family in (4, 6):
        reserved = RESERVED_FAMILIES[family]
        label = (f'OFF 无 -4 策略规则 18388–18395/18400–18402' if family == 4 else
                 f'OFF 无 -6 策略规则 18388–18392/18402')
        try:
            entries = ip_json([IP, '-N', '-j', f'-{family}', 'rule', 'show'])
        except Unverified as ex:
            yield UNVERIFIED, label, str(ex)
        else:
            rules = sorted({e.get('priority') for e in entries if isinstance(e, dict) and e.get('priority') in reserved})
            yield (FAIL, label, f'仍有优先级 {rules}') if rules else (PASS, label, '没有')
    for family in (4, 6):
        label = f'OFF 无 -{family} 路由表 {TABLE} 的路由'
        try:
            entries = ip_json([IP, '-N', '-j', f'-{family}', 'route', 'show', 'table', 'all'])
        except Unverified as ex:
            yield UNVERIFIED, label, str(ex)
        else:
            routes = [e for e in entries if isinstance(e, dict) and str(e.get('table')) == TABLE]
            yield (FAIL, label, f'仍有 {len(routes)} 条') if routes else (PASS, label, '没有')


def check_off_route(ctx):
    _, dev = ctx.gateway()
    yield route_line(f'OFF 内核路由 UID {NOBODY} → {PUBLIC_V4}', PUBLIC_V4, NOBODY, dev, 'main')


def check_off_direct(ctx):
    label = f'OFF 直连 HTTPS {ctx.direct_url}'
    try:
        status, body = fetch(ctx.direct_url, ctx.timeout)
    except (OSError, ValueError) as ex:
        yield FAIL, label, describe(ex)
        return
    yield (PASS if status == 200 else FAIL), label, f'HTTP {status} {body.decode("utf-8", "replace").strip()[:60]}'


def check_boot_unit(ctx):
    label = f'开机复位单元 {BOOT_SERVICE}'
    r = command([SYSTEMCTL, 'show', BOOT_SERVICE, '--property=' + ','.join(BOOT_PROPS)])
    if r.returncode:
        yield UNVERIFIED, label, f'systemctl show 失败：{r.stderr.strip() or f"exit {r.returncode}"}'
        return
    values = dict(line.split('=', 1) for line in r.stdout.splitlines() if '=' in line)
    missing = [key for key in BOOT_PROPS if key not in values]
    if missing:
        yield UNVERIFIED, label, '缺少属性：' + ', '.join(missing)
        return
    faults = []
    if values['LoadState'] != 'loaded':
        faults.append(f'LoadState={values["LoadState"]}')
    elif values['FragmentPath'] != BOOT_UNIT_PATH:
        faults.append(f'FragmentPath={values["FragmentPath"] or "（无）"}')
    if values['DropInPaths'].strip():
        faults.append(f'存在覆盖 {values["DropInPaths"].strip()}')
    if values['UnitFileState'] != 'enabled':
        faults.append(f'UnitFileState={values["UnitFileState"]}（未启用开机复位）')
    if values['NeedDaemonReload'] != 'no':
        faults.append(f'NeedDaemonReload={values["NeedDaemonReload"]}')
    if faults:
        yield FAIL, label, '；'.join(faults)
    else:
        yield PASS, label, f'loaded / enabled（{BOOT_UNIT_PATH}）'


# (label for a line of its own when the check cannot be carried out, the check)
ON_CHECKS = (('内核路由', check_kernel_path), ('IPv6 公网阻断', check_ipv6), ('系统解析', check_resolver),
             ('DNS 接管', check_dns_takeover), ('防直连', check_anti_leak),
             ('公网 ICMP', check_icmp_public), ('私网直连', check_private_ping), ('HTTPS', check_https),
             ('UDP', check_udp), ('开机复位', check_boot_unit), ('部署指纹', check_fingerprint))
OFF_CHECKS = (('OFF 残留', check_off_residue), ('OFF 路由', check_off_route), ('系统解析', check_resolver),
              ('OFF 直连 HTTPS', check_off_direct), ('开机复位', check_boot_unit), ('部署指纹', check_fingerprint))


def exit_code(counts):
    return 1 if counts[FAIL] else 2 if counts[UNVERIFIED] else 0


def run_checks(checks, ctx, out=print):
    counts = {PASS: 0, FAIL: 0, UNVERIFIED: 0}

    def emit(status, label, detail):
        counts[status] += 1
        out(f'{status}: {label} — {detail}')

    for label, fn in checks:
        try:
            for line in fn(ctx):
                emit(*line)
        except Unverified as ex:
            emit(UNVERIFIED, label, str(ex))
        except Exception as ex:      # a surprise inside the check is no evidence either way
            emit(UNVERIFIED, label, f'检查本身出错：{type(ex).__name__}: {ex}')
    code = exit_code(counts)
    out(f'汇总：PASS {counts[PASS]}，FAIL {counts[FAIL]}，UNVERIFIED {counts[UNVERIFIED]}；退出码 {code}')
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description='WSL 全流量代理的只读验收（普通用户运行，不改动任何配置）')
    parser.add_argument('--expect', choices=('on', 'off'), help=f'预期状态；默认按 {RUNTIME} 是否存在')
    parser.add_argument('--https-url', default='https://www.google.com/generate_204',
                        help='ON：经代理访问的 HTTPS 地址（应返回 204 或 200）')
    parser.add_argument('--direct-url', default='https://icanhazip.com', help='OFF：直连访问的 HTTPS 地址')
    parser.add_argument('--timeout', type=float, default=8.0, help='每个探测的秒数（默认 8）')
    args = parser.parse_args(argv)
    expect = args.expect or ('on' if RUNTIME.exists() else 'off')
    print(f'验收：预期 {expect.upper()}' + ('' if args.expect else f'（按 {RUNTIME} 判断）'))
    ctx = Ctx(args.timeout, args.https_url, args.direct_url)
    return run_checks(ON_CHECKS if expect == 'on' else OFF_CHECKS, ctx)


if __name__ == '__main__':
    sys.exit(main())
