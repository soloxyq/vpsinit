#!/usr/bin/python3 -I
"""Read-only diagnostics for a Docker TUN deployment."""

import argparse
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import struct
import subprocess
import sys
import threading
import time


HERE = Path(__file__).resolve()
LIBDIR = Path('/usr/local/lib/docker-tun')
IF_INET6 = Path('/proc/net/if_inet6')
LOADED = Path('/run/docker-tun.loaded')
STATE = Path('/run/docker-tun.state')     # the entrypoint's line on the last start of the core
PROC = Path('/proc')
CORE = Path('/usr/local/bin/sing-box')
# What the entrypoint's setpriv leaves the core: an account of its own and CAP_NET_ADMIN.
CORE_ACCOUNT, CORE_ID = 'docker-tun-core', 990
CORE_CAPABILITIES = 1 << 12
TUN_DEVICE = Path('/dev/net/tun')       # its mode is that of the host's node: the core must open it as UID 990
# Why a start of the core failed, by the step the entrypoint recorded.
STEPS = {
    'config': '配置读不出，或者与网络冲突（如 TUN 子网被占用、上游没有路由）',
    'check': 'sing-box check 没有通过（配置不被接受，或者核心二进制缺失、损坏）',
    'record': '写不了加载记录',
    'tun': 'sing-box 没有建好 TUN，或者在那之前就退出了',
    'attach': '挂上 TUN 路由之后核对不通过',
    'exited': '运行中退出',
}
CA_BUNDLE = Path('/etc/ssl/certs/ca-certificates.crt')     # what the core itself (Go) reads
SOCKS_REPLIES = {1: '一般失败', 2: '规则不允许', 3: '网络不可达', 4: '主机不可达', 5: '连接被拒绝',
                 6: 'TTL 过期', 7: '不支持该命令', 8: '不支持该地址类型'}
EXIT_URL = 'https://api.ipify.org'
# The kernel's socket tables, read instead of connecting: sshd -e logs every connection.
SOCKETS = (Path('/proc/net/tcp'), Path('/proc/net/tcp6'))
SSH_PORT = 22               # the container side of the published port
LISTEN = '0A'
DNS_QUESTION = b'\x07example\x03com\x00\x00\x01\x00\x01'
# Keys of the DoH server that the probe reproduces or that do not change the request. The core accepts
# "method" but sent POST even with method GET (measured with sing-box 1.14.4), so the probe always POSTs.
DOH_SERVER_KEYS = {'type', 'tag', 'server', 'server_port', 'path', 'tls', 'detour', 'domain_resolver', 'method'}
DOH_TLS_KEYS = {'enabled', 'server_name', 'insecure'}
STUN_COOKIE = 0x2112A442
STUN_SERVER = 'stun.l.google.com:19302'
# Source name in the repository and the path it is installed to.
INSTALLED = {
    'entrypoint.sh': Path('/usr/local/sbin/docker-tun-entrypoint'),
    'status.py': Path('/usr/local/bin/docker-tun-status'),
    'config.py': LIBDIR / 'config.py',
    'policy.py': LIBDIR / 'policy.py',
    'sing-box.json': Path('/etc/sing-box/docker-tun.json'),
}


class Notice(str):
    """A result that is worth knowing but does not fail the check."""


class StageError(RuntimeError):
    """The probe of the upstream failed at one stage: connect, greeting, request, tls or doh."""

    def __init__(self, stage, message):
        super().__init__(message)
        self.stage = stage


def output(argv, timeout):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f'{argv[0]} 超过 {timeout:g}s') from error
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f'{argv[0]} 退出码 {result.returncode}')
    return result.stdout.strip()


def ip_objects(*args):
    return json.loads(output(['ip', '-j', '-4', *map(str, args)], 3))


def helper(name, *args):
    """Run config.py or policy.py: the copy beside this file, or the installed one."""
    path = INSTALLED[name] if HERE == INSTALLED['status.py'] else HERE.with_name(name)
    return output([sys.executable, '-I', str(path), *map(str, args)], 5)


def read_settings(config):
    tun, address, upstream, port = helper('config.py', config).split()
    return tun, address, upstream, port


def direct_networks():
    return tuple(map(ipaddress.IPv4Network, helper('policy.py', 'direct-cidrs').split()))


def private_probe(direct, upstream, address):
    """A unicast route lookup inside the direct ranges, independent of the upstream exception."""
    preferred = ipaddress.IPv4Address('192.168.1.1')
    tun = ipaddress.IPv4Interface(address).network
    excluded = {entry['local'] for link in ip_objects('addr', 'show') for entry in link.get('addr_info', [])}
    excluded.add(upstream)
    for network in sorted(direct, key=lambda net: preferred not in net):
        start = 1 if network.prefixlen < 31 else 0
        first, last = network[start], network[-1 - start]
        # Even in a large direct range, only skip as many addresses as this host holds.
        # One end can be inside the TUN subnet, so try both ends.
        for offset in range(min(len(excluded) + 1, network.num_addresses)):
            for target in (preferred, first + offset, last - offset):
                if (first <= target <= last and str(target) not in excluded and target not in tun
                        and not (target.is_multicast or target.is_loopback or target.is_reserved or target.is_unspecified)):
                    return str(target)
    return None


def tun_status(tun, address):
    interface, = ip_objects('addr', 'show', 'dev', tun)
    addresses = [f"{info['local']}/{info['prefixlen']}" for info in interface.get('addr_info', [])]
    if 'UP' not in interface.get('flags', []) or addresses != [address]:
        raise RuntimeError(f"{tun} flags={interface.get('flags', [])}, IPv4={addresses}，预期 UP 和 {address}")
    return f'{tun} UP {address}'


def exposed(info):
    """Require root ownership and no group/other writes. With a POSIX access ACL the group bits
    are its mask, even on a root:root file, so a writable mask also fails the check."""
    return bool(info.st_uid or info.st_mode & 0o022)


def files_status():
    """Walk from / down, stopping at an untrusted directory before reading anything below it."""
    checked = set()
    for path in (*INSTALLED.values(), CORE):
        for item in (*reversed(path.parents), path):
            if item in checked:
                continue
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode):
                raise RuntimeError(f'是符号链接：{item}')
            if exposed(info):
                raise RuntimeError(f'须由 root 所有且禁止组及其他用户写入（含 ACL 掩码）：{item}')
            if not (stat.S_ISREG(info.st_mode) if item == path else stat.S_ISDIR(info.st_mode)):
                raise RuntimeError(f'路径类型异常：{item}')
            checked.add(item)
    return f'{len(checked)} 项部署文件与上级目录只有 root 能改写'


def ssh_status():
    """Who listens on the SSH port, from the kernel's socket tables: nothing is sent."""
    owners = set()
    for table in SOCKETS:
        try:
            lines = table.read_text().splitlines()[1:]
        except FileNotFoundError:
            continue
        for line in lines:
            fields = line.split()
            if len(fields) > 7 and fields[3] == LISTEN and int(fields[1].rpartition(':')[2], 16) == SSH_PORT:
                owners.add(int(fields[7]))
    if owners - {0}:
        raise RuntimeError(f'端口 {SSH_PORT} 有 uid {"、".join(map(str, sorted(owners - {0})))} 的进程在监听，不是 sshd')
    if not owners:
        raise RuntimeError(f'端口 {SSH_PORT} 没有进程监听，SSH 不可用（入口约每 10 秒重试，原因见 docker logs）')
    return f'root 在端口 {SSH_PORT} 监听'


def policy_status(tun, upstream):
    return helper('policy.py', 'audit', tun, upstream)


def egress_status(tun, upstream):
    """The second layer, which drops what a socket bound to an interface would send past the TUN."""
    if os.geteuid():
        return Notice('只有 root 读得出 iptables 规则，以 root 运行才核对（HEALTHCHECK 和 docker exec 默认就是 root）')
    return helper('policy.py', 'egress', tun, upstream)


def digest(path):
    hashed = hashlib.sha256()
    with path.open('rb') as file:
        for chunk in iter(lambda: file.read(1 << 20), b''):
            hashed.update(chunk)
    return hashed.hexdigest()


def core_may_open(info):
    """Whether the core's account (UID and GID 990, no other group) may read and write a file of this owner and
    mode: the owner's bits decide for the owner, the group's for the group, the others' for the rest."""
    if info.st_uid == CORE_ID:
        return info.st_mode & 0o600 == 0o600
    if info.st_gid == CORE_ID:
        return info.st_mode & 0o060 == 0o060
    return info.st_mode & 0o006 == 0o006


def core_status():
    """The core the entrypoint started last, as it recorded it, held against the process itself."""
    try:
        words = STATE.read_text().split()
    except FileNotFoundError:
        return Notice(f'没有 {STATE}（入口版本较旧，或者入口写不了它），无法核对核心进程')
    if len(words) == 3 and words[0] == 'ready' and words[1].isdigit() and words[2].isdigit():
        return core_process(*words[1:])
    if words == ['starting']:
        raise RuntimeError('核心正在启动')
    if len(words) == 5 and words[0] == 'down' and words[1].isdigit():
        _, next_start, failures, step, code = words
        reason = STEPS.get(step, step) + (f'（状态 {code}）' if step == 'exited' and code != '-' else '')
        try:
            device = TUN_DEVICE.stat()
        except OSError:
            device = None
        if step == 'tun' and device and not core_may_open(device):
            reason += (f'：{TUN_DEVICE} 是 {stat.filemode(device.st_mode)}（属主 {device.st_uid}、属组 '
                       f'{device.st_gid}），核心以 UID {CORE_ID} 打不开它，请检查该设备在容器内的属主、属组与读写权限')
        wait = int(next_start) - int(time.time())
        when = f'约 {wait} 秒后再启动' if wait > 0 else '马上再启动'
        raise RuntimeError(f'核心没有运行：{reason}；连续第 {failures} 次，{when}（间隔从 2 秒加倍到 30 秒，'
                           '详情见宿主上的 docker logs）')
    raise RuntimeError(f'{STATE} 的内容无法识别')


def core_process(pid, start):
    """A recorded core that still runs, as sing-box run, with no more privilege than the entrypoint gave it."""
    base = PROC / pid
    try:
        after = (base / 'stat').read_text().rpartition(') ')[2].split()
        argv = (base / 'cmdline').read_bytes().split(b'\0')
        fields = dict(line.split(':', 1) for line in (base / 'status').read_text().splitlines() if ':' in line)
    except (FileNotFoundError, ProcessLookupError):
        after = []
    if after[19:20] != [start]:
        raise RuntimeError(f'入口记录的核心（PID {pid}）已经退出，入口约 1 秒内发现，再按间隔重启它')
    if after[0] == 'Z' or argv == [b'']:
        raise RuntimeError(f'入口记录的核心（PID {pid}）刚退出，入口约 1 秒内发现，再按间隔重启它')
    if argv[:2] != [str(CORE).encode(), b'run']:
        raise RuntimeError(f'PID {pid} 已经不是 {CORE} run')
    ids = [fields[key].split() for key in ('Uid', 'Gid', 'Groups')]
    if ids != [[str(CORE_ID)] * 4, [str(CORE_ID)] * 4, []]:
        raise RuntimeError(f'核心（PID {pid}）不是以 {CORE_ACCOUNT}（UID、GID {CORE_ID}）运行：'
                           f'Uid={" ".join(ids[0])}，Gid={" ".join(ids[1])}，附加组={" ".join(ids[2]) or "无"}')
    caps = {key: int(fields[key], 16) for key in ('CapInh', 'CapPrm', 'CapEff', 'CapBnd', 'CapAmb')}
    detail = '，'.join(f'{key}={value:#x}' for key, value in caps.items())
    no_new_privs = fields['NoNewPrivs'].strip()
    if any(value & ~CORE_CAPABILITIES for value in caps.values()) or no_new_privs != '1':
        raise RuntimeError(f'核心（PID {pid}）的权限超出预期：{detail}，NoNewPrivs={no_new_privs}')
    held = '只有 NET_ADMIN' if all(value == CORE_CAPABILITIES for value in caps.values()) else detail
    return f'PID {pid} 在运行，以 {CORE_ACCOUNT}（UID {CORE_ID}）运行，{held}，带 no_new_privs'


def loaded_status(config, running=None):
    """The configuration and, since 2026-12, the binary the core was started with, as the entrypoint recorded them."""
    if running is False:
        return Notice('核心没有在运行（见「核心进程」），无从核对它加载的配置')
    try:
        loaded = LOADED.read_text().split()
    except FileNotFoundError:
        return Notice(f'没有 {LOADED}（入口版本较旧），无法核对核心加载的配置')
    if loaded[:1] != [digest(config)]:
        raise RuntimeError(f'{config} 在核心启动之后改过，核心下次启动才生效')
    if len(loaded) < 2:
        return f'核心加载的就是 {config}（入口版本较旧，没有记录二进制）'
    if loaded[1] != digest(CORE):
        raise RuntimeError(f'{CORE} 在核心启动之后换过，核心下次启动才生效')
    return f'核心加载的就是 {config} 和 {CORE}'


def ipv6_status():
    lines = IF_INET6.read_text().splitlines() if IF_INET6.exists() else []
    active = sorted({line.split()[-1] for line in lines} - {'lo'})
    if active:
        raise RuntimeError(f'{"、".join(active)} 有 IPv6 地址，此部署只接管 IPv4，公网 IPv6 可能直连')
    return '没有接口持有 IPv6 地址'


def route(target):
    selection, = ip_objects('route', 'get', target)
    return selection['dev'], str(selection.get('table', 'main'))


def unrouted(target, error):
    """What the kernel's refusal to choose a route for target means for a socket bound to no device."""
    if 'No route to host' in str(error):
        return (f'{target} 被拒（内核：No route to host）：表 2022 没有 TUN 路由，没绑定网卡的连接不会直连'
                '（强绑网卡的见「出站过滤」）')
    if 'Network is unreachable' in str(error):
        return f'{target} 没有任何路由（内核：Network is unreachable），不会直连'
    return f'无法核实 {target} 的去向：{error}'


def route_status(target, tun, through_tun):
    if not through_tun:
        device, table = route(target)
    else:
        try:
            device, table = route(target)
        except RuntimeError as error:
            raise RuntimeError(unrouted(target, error)) from None
    detail = f'{target} dev {device} table {table}'
    if through_tun:
        if device in (tun, 'lo') and (device, table) != (tun, '2022'):
            raise RuntimeError(f'{detail}，预期经 {tun} 表 2022')
        if device != tun:
            raise RuntimeError(f'{detail}：没绑定网卡的公网连接会从 {device} 直连，不经 {tun}')
    elif device in (tun, 'lo') or table not in ('main', '254'):
        raise RuntimeError(f'{detail}，预期经 main 表和原网络接口')
    return detail


def private_route_status(target, tun, direct, upstream, address):
    target = target or private_probe(direct, upstream, address)
    if target is None:
        return Notice('直连网段中没有合适的单播测试地址，已跳过')
    return route_status(target, tun, False)


def nameservers():
    servers = []
    for line in Path('/etc/resolv.conf').read_text().splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0] == 'nameserver':
            servers.append(fields[1])
    return servers[:3] or ['127.0.0.1']


def dns_path(server, tun, direct):
    addr = ipaddress.ip_address(server)
    if addr.version != 4:
        raise ValueError(f'{server} 是 IPv6 地址，此部署禁用 IPv6')
    try:
        device, table = route(server)
    except RuntimeError as error:
        raise RuntimeError(unrouted(server, error)) from None
    detail = f'{server} dev {device} table {table}'
    if device == tun and table == '2022':
        return detail + '，进入 TUN DNS'
    if device == 'lo':
        resolver = 'Docker 内置 DNS' if server == '127.0.0.11' else '本地解析器'
        return Notice(f'{detail}，{resolver}代查，其上游路径未知')
    if table in ('main', '254') and any(addr in network for network in direct):
        return Notice(f'{detail}，局域网 DNS 直连，查询的域名不经代理')
    if device != tun:
        raise RuntimeError(f'{detail}：DNS 查询会从 {device} 直连，不经 {tun}')
    raise RuntimeError(f'{detail}，DNS 在预期路径之外')


def dns_reply(reply, transaction, query_size):
    """The number of records in reply, an answer to the query with this ID; ValueError if it has none."""
    if len(reply) < 12 or reply[:2] != transaction:
        raise ValueError('DNS 响应 ID 或长度异常')
    flags, questions, answers = struct.unpack_from('!3H', reply, 2)
    # An answer that the header counts must also be there: more than the bytes of the query itself.
    if not flags & 0x8000 or flags & 0x020f or questions != 1 or not answers or len(reply) <= query_size:
        raise ValueError(f'DNS A 查询无有效应答，flags=0x{flags:04x} answers={answers}')
    return answers


def dns_query():
    transaction = secrets.token_bytes(2)
    return transaction, transaction + struct.pack('!5H', 0x0100, 1, 0, 0, 0) + DNS_QUESTION


def final_dns_server(settings):
    dns = settings['dns']
    servers = dns['servers']
    final = dns.get('final')
    return dns, next((item for item in servers if final and item.get('tag') == final), servers[0])


def doh_server(settings):
    """Address, port, TLS name, path and whether the certificate is checked, of the DNS server that
    dns.final names: what the core asks the upstream for before anything else."""
    _, server = final_dns_server(settings)
    if server.get('type') != 'https':
        raise ValueError(f'核心的 DNS 服务器类型是 {server.get("type")}，不是 https')
    address = str(ipaddress.IPv4Address(server['server']))
    port = server.get('server_port')
    if port is None or type(port) is int and port == 0:
        port = 443
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError(f'无效的 DoH 端口 {port}')
    tls = server.get('tls') or {}
    name, path = tls.get('server_name') or address, server.get('path') or '/dns-query'
    if not isinstance(name, str) or not isinstance(path, str):
        raise TypeError('DoH 的 server_name 和 path 必须是字符串')
    return address, port, name, path, not tls.get('insecure')


def doh_custom(settings):
    """(last reproducible stage, server options not reproduced, DNS routing features that may pick another endpoint)."""
    dns, server = final_dns_server(settings)
    tls = server.get('tls') or {}
    trust = settings.get('certificate') or {}     # the core's own trust store, for every TLS it makes
    if not isinstance(tls, dict) or not isinstance(trust, dict):
        raise TypeError('DoH 的 tls 和顶层的 certificate 必须是对象')
    # The probe trusts the Debian bundle, the store "system" of the core; other stores and added CAs it
    # cannot reproduce, so it stops after CONNECT rather than call a certificate the core trusts bad.
    tls_extra = (['tls.enabled=false'] if tls.get('enabled', True) is False else []) + [
        f'tls.{key}' for key in sorted(set(tls) - DOH_TLS_KEYS) if tls[key]] + (
        [f'certificate.store={trust["store"]}'] if trust.get('store') not in (None, '', 'system') else []) + [
        f'certificate.{key}' for key in sorted(set(trust) - {'store'}) if trust[key]]
    path = server.get('path') or '/dns-query'
    http_extra = [key for key in sorted(set(server) - DOH_SERVER_KEYS) if server[key]]
    if isinstance(path, str) and (not path.startswith('/') or '?' in path):
        http_extra.append('path')
    if dns.get('client_subnet'):
        http_extra.append('dns.client_subnet')
    fakeip = dns.get('fakeip')
    routing = [name for name, used in (('dns.rules', dns.get('rules')),
                                       ('dns.fakeip', fakeip.get('enabled') if isinstance(fakeip, dict) else fakeip))
               if used]
    stage = 'request' if tls_extra else 'tls' if http_extra else 'doh'
    return stage, tls_extra + http_extra, routing


def forwarding_status(upstream, port, doh, timeout, clock=time.monotonic, *, stage='doh'):
    """Ask the upstream for what the core needs from it, one step after another within one deadline: the
    SOCKS5 greeting, a CONNECT to the DoH server, TLS by that server's name and one DoH query. Each step
    has its own message. Without doh, only the greeting."""
    started = clock()
    deadline = started + timeout
    endpoint = f'{upstream}:{port}'

    def left():
        remaining = deadline - clock()
        if remaining <= 0:
            raise socket.timeout(f'{timeout:g} 秒内没有完成')
        return remaining

    def read(stream, size, partial=False):
        data = b''
        while len(data) < size:     # an answer may arrive in pieces
            stream.settimeout(left())
            part = stream.recv(size - len(data))
            if not part:
                if partial:
                    break
                raise ConnectionError('对方关闭了连接')
            data += part
        return data

    try:
        link = socket.create_connection((upstream, int(port)), timeout=min(4, left()))
    except OSError as error:
        raise StageError('connect', f'连不上 {endpoint}（{error}）：上游代理没有运行、它所在的机器在睡眠，'
                                    '或者地址、端口不对') from None
    with link:
        try:
            link.settimeout(left())
            link.sendall(b'\x05\x01\x00')
            greeting = read(link, 2, partial=True)
        except OSError as error:
            raise StageError('greeting', f'{endpoint} 的 SOCKS5 握手没有完成（{error}）') from None
        if greeting != b'\x05\x00':
            raise StageError('greeting', f'{endpoint} 没有接受无认证 SOCKS5（应答 {greeting.hex() or "为空"}）')
        if doh is None:
            return f'{endpoint} 接受无认证 SOCKS5'
        # Only here: --local, the HEALTHCHECK and --fingerprint on the host never need it.
        import ssl
        address, server_port, name, path, verify = doh
        target = f'{name}（{address}:{server_port}）'
        try:
            link.settimeout(left())
            link.sendall(b'\x05\x01\x00\x01' + socket.inet_aton(address) + struct.pack('!H', server_port))
            head = read(link, 4)
            if head[0] != 5 or head[2] != 0:
                raise StageError('request', f'{endpoint} 对 CONNECT 的应答格式不对（{head.hex()}）')
            if head[1]:
                raise StageError('request', f'{endpoint} 拒绝代理到 {address}:{server_port}（SOCKS5 应答码 '
                                            f'{head[1]}：{SOCKS_REPLIES.get(head[1], "未知")}），节点可能不可用')
            if head[3] == 3:
                size = read(link, 1)[0]
            elif head[3] in (1, 4):
                size = 4 if head[3] == 1 else 16
            else:
                raise StageError('request', f'{endpoint} 对 CONNECT 的应答里有不认识的地址类型 {head[3]}')
            read(link, size + 2)
        except OSError as error:
            raise StageError('request', f'{endpoint} 对 CONNECT 没有完整应答（{error}）') from None
        if stage == 'request':
            return f'{endpoint} 经 SOCKS5 连上 {target}'
        context = ssl.create_default_context(cafile=str(CA_BUNDLE) if CA_BUNDLE.is_file() else None)
        if not verify:          # tls.insecure: the core does not check the certificate either
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
        try:
            link.settimeout(left())
            stream = context.wrap_socket(link, server_hostname=name)
        except ssl.CertificateError as error:
            raise StageError('tls', f'经上游到 {target} 的证书校验失败（{error}）：连接被拦截、本机时间不对或缺 CA') from None
        except (OSError, ValueError) as error:
            raise StageError('tls', f'经上游到 {target} 的 TLS 失败（{error}）：节点不可用、订阅失效或者被拦截') from None
        checked = '证书有效' if verify else '证书没有校验（配置里是 tls.insecure）'
        with stream:
            if stage == 'tls':
                return f'{endpoint} 经 SOCKS5 到 {target}，{checked}'
            host_header = name if server_port == 443 else f'{name}:{server_port}'
            transaction, query = dns_query()
            # As the core asks: a POST with the query as its body (an upstream may take nothing else).
            request = (f'POST {path} HTTP/1.0\r\nHost: {host_header}\r\nContent-Type: application/dns-message\r\n'
                       f'Accept: application/dns-message\r\nContent-Length: {len(query)}\r\n'
                       'Connection: close\r\n\r\n').encode() + query
            answer = b''
            try:
                stream.settimeout(left())
                stream.sendall(request)
                while len(answer) < 65536:
                    stream.settimeout(left())
                    try:
                        part = stream.recv(65536 - len(answer))
                    except ssl.SSLEOFError:     # closed without close_notify: the end all the same
                        part = b''
                    if not part:
                        break
                    answer += part
            except OSError as error:
                raise StageError('doh', f'经上游向 {target} 的 DoH 查询没有完成（{error}）') from None
    head, separator, body = answer.partition(b'\r\n\r\n')
    line = head.split(b'\r\n', 1)[0].decode('latin-1')
    if not separator or line.split()[1:2] != ['200']:
        raise StageError('doh', f'{target} 的 DoH 应答是 {line or "空的"}')
    try:
        dns_reply(body, transaction, len(query))
    except ValueError as error:
        raise StageError('doh', f'{target} 的 DoH 应答不对：{error}') from None
    return f'{endpoint} 经 SOCKS5 到 {target}，{checked}，DoH 有应答（{clock() - started:.2f} 秒）'


def upstream_status(config, upstream, port, timeout, stale=False):
    """The upstream asked for the core's first need, the DoH query of its DNS server, as the core asks."""
    try:
        settings = json.loads(config.read_text(encoding='utf-8'))
        doh = doh_server(settings)
        stage, skipped, routing = doh_custom(settings)
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        greeting = forwarding_status(upstream, port, None, timeout)
        return Notice(f'{greeting}；只验证了握手：读不出核心的 DoH 服务器（{error}）')
    note = '（按磁盘上的配置探测，核心加载的与它不同）' if stale else ''
    address, server_port, name, _, _ = doh
    target = f'{name}（{address}:{server_port}）'
    try:
        said = forwarding_status(upstream, port, doh, timeout, stage=stage)
    except StageError as error:
        if routing and error.stage not in ('connect', 'greeting'):
            return Notice(f'{upstream}:{port} 接受无认证 SOCKS5；默认端点 {target} 未通过（{error}），'
                          f'配置含 {"、".join(routing)}，实际查询未必走该端点{note}')
        raise StageError(error.stage, f'{error}{note}') from None
    if not skipped and not routing:
        return said + note
    reasons = []
    if skipped:
        what = 'TLS 和 DoH 查询' if stage == 'request' else 'DoH 查询'
        reasons.append(f'未发 {what}（无法复现配置中的 {"、".join(skipped)}）')
    if routing:
        reasons.append(f'配置含 {"、".join(routing)}，只测了默认端点 {target}，实际查询未必走它')
    return Notice(f'{said}；{"；".join(reasons)}{note}')


def dns_answer(server, timeout):
    server = str(ipaddress.IPv4Address(server))
    transaction, query = dns_query()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(timeout)
        client.connect((server, 53))
        client.send(query)
        reply = client.recv(4096)
    return f'example.com A 有应答（{dns_reply(reply, transaction, len(query))} 条记录）'


# Added to a failing DNS answer when the same DoH query went through the upstream directly.
STUCK_CORE = ('；同一个 DoH 查询经上游直接发出时正常，问题在核心或它的 DNS 接管。核心进程还在时入口不会重启它：'
              '以 root 执行 kill "$(pidof sing-box)"，入口随即重新启动核心')


def answer_status(server, timeout, hint=''):
    try:
        return dns_answer(server, timeout)
    except (OSError, ValueError) as error:
        raise RuntimeError(f'{error}{hint}') from None


def https_status(url, timeout):
    code = output(['curl', '--disable', '--proxy', '', '--noproxy', '*', '--proto', '=https',
                   '-4fsS', '--max-time', str(timeout), '--output', '/dev/null',
                   '--write-out', '%{http_code}', '--', url], timeout + 1)
    if not code.startswith('2'):
        raise RuntimeError(f'HTTP {code}')
    return f'{url} HTTP {code}'


def stun_mapped(reply, transaction):
    """The IPv4 a STUN server saw, from a Binding success response (RFC 5389) to this request."""
    if len(reply) < 20:
        raise ValueError('STUN 响应过短')
    kind, length, cookie = struct.unpack_from('!HHI', reply)
    if kind != 0x0101 or cookie != STUN_COOKIE or reply[8:20] != transaction or len(reply) != 20 + length:
        raise ValueError('STUN 响应与请求不匹配')
    offset = 20
    while offset + 4 <= len(reply):
        attribute, size = struct.unpack_from('!HH', reply, offset)
        value = reply[offset + 4:offset + 4 + size]
        if attribute == 0x0020 and size == 8 and len(value) == 8 and value[1] == 1:
            return str(ipaddress.IPv4Address(int.from_bytes(value[4:], 'big') ^ STUN_COOKIE))
        offset += 4 + (size + 3 & ~3)
    raise ValueError('STUN 响应没有 IPv4 映射地址')


def exit_address(timeout):
    """The IPv4 that an HTTPS server sees, asked for as the HTTPS check asks for its page."""
    text = output(['curl', '--disable', '--proxy', '', '--noproxy', '*', '--proto', '=https', '-4fsS',
                   '--max-time', str(timeout), '--max-filesize', '100', '--', EXIT_URL], timeout + 1)
    return str(ipaddress.IPv4Address(text))


def resolve_udp(host, port, timeout):
    """Resolve host:port to an IPv4 UDP endpoint within timeout; a daemon thread cannot hold up exit."""
    box = []

    def lookup():
        try:
            box.append((True, socket.getaddrinfo(host, port, socket.AF_INET,
                                                 socket.SOCK_DGRAM, socket.IPPROTO_UDP)[0][4]))
        except (OSError, IndexError) as error:
            box.append((False, error))

    thread = threading.Thread(target=lookup, daemon=True)
    thread.start()
    thread.join(timeout)
    if not box:
        raise socket.timeout(f'解析 {host} 超过 {timeout:g} 秒')
    ok, value = box[0]
    if not ok:
        raise OSError(f'解析 {host} 失败：{value}') from None
    return value


def udp_status(server, timeout, clock=time.monotonic):
    host, _, port = server.rpartition(':')
    deadline = clock() + timeout
    endpoint = resolve_udp(host, int(port), timeout)
    transaction = secrets.token_bytes(12)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        remaining = deadline - clock()
        if remaining <= 0:
            raise socket.timeout(f'{timeout:g} 秒内没有完成')
        client.settimeout(remaining)
        client.connect(endpoint)
        client.send(struct.pack('!HHI', 0x0001, 0, STUN_COOKIE) + transaction)
        remaining = deadline - clock()
        if remaining <= 0:
            raise socket.timeout(f'{timeout:g} 秒内没有完成')
        client.settimeout(remaining)
        seen = stun_mapped(client.recv(2048), transaction)
    said = f'{server} 看到的出口 {seen}'
    try:
        https = exit_address(timeout)
    except (OSError, RuntimeError, ValueError) as error:
        return Notice(f'{said}；无法与 HTTPS 出口比较（{error}）')
    if https != seen:
        return Notice(f'{said}，HTTPS 出口却是 {https}：UDP 与 TCP 走了不同的出口（节点本来就分开出口时除外）')
    return f'{said}，与 HTTPS 出口相同'


def fingerprint():
    """Short hashes of this deployment's files, to compare a container with a checkout."""
    checkout = HERE.with_name('config.py').is_file()
    for name, installed in INSTALLED.items():
        path = HERE.with_name(name) if checkout else installed
        print(hashlib.sha256(path.read_bytes()).hexdigest()[:12], name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=INSTALLED['sing-box.json'])
    parser.add_argument('--private', type=ipaddress.IPv4Address, help='私网路由测试地址，默认从直连网段选择')
    parser.add_argument('--https-url', default='https://api.ipify.org')
    parser.add_argument('--timeout', type=float, default=5, help='每个联网探测的超时秒数（1–30）')
    parser.add_argument('--local', action='store_true', help='只检查本机的接口、路由和策略，不发任何网络请求')
    parser.add_argument('--udp', nargs='?', const=STUN_SERVER, metavar='HOST:PORT',
                        help=f'另用 STUN 检查普通 UDP，默认 {STUN_SERVER}')
    parser.add_argument('--fingerprint', action='store_true', help='只打印部署文件的哈希前缀')
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or not 1 <= args.timeout <= 30:
        parser.error('--timeout 必须在 1 到 30 秒之间')
    if args.udp is not None:
        endpoint = re.fullmatch(r'[^:\s]+:([0-9]{1,5})', args.udp)
        if not endpoint or not 1 <= int(endpoint[1]) <= 65535:
            parser.error('--udp 需要 主机:端口，端口在 1 到 65535 之间')
    if args.fingerprint:
        try:
            fingerprint()
        except OSError as error:
            print(f'[ERROR] 无法读取部署文件：{error}', file=sys.stderr)
            return 2
        return 0
    for tool in ('ip',) if args.local else ('ip', 'curl'):
        if not shutil.which(tool):
            print(f'[ERROR] 找不到 {tool}', file=sys.stderr)
            return 2
    ok = True

    def check(label, function, *values):
        """True for a PASS, None for a WARN, False for a FAIL."""
        nonlocal ok
        try:
            result = function(*values)
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            print(f'[FAIL] {label}：{error}')
            ok = False
            return False
        print(f'[{"WARN" if isinstance(result, Notice) else "PASS"}] {label}：{result}')
        return None if isinstance(result, Notice) else True

    # Check the installed helpers before running either of them as root.
    if not check('部署文件', files_status):
        check('核心进程', core_status)   # Still report a missing core and its last attempted start.
        return 1
    try:
        tun, address, upstream, port = read_settings(args.config)
        direct = direct_networks()
    except (OSError, RuntimeError, ValueError) as error:
        print(f'[ERROR] 无法读取配置 {args.config}：{error}', file=sys.stderr)
        return 2

    tun_up = check('TUN 接口', tun_status, tun, address)
    intact = check('策略规则与防直连路由', policy_status, tun, upstream)
    filtered = check('出站过滤', egress_status, tun, upstream)
    check('IPv6', ipv6_status)
    running = check('核心进程', core_status)
    loaded = check('核心配置', loaded_status, args.config, running)
    check('SSH 服务', ssh_status)
    public = '1.1.1.1' if upstream == '8.8.8.8' else '8.8.8.8'
    check('公网路由', route_status, public, tun, True)
    direct_to_upstream = check(f'SOCKS5 上游路由（端口 {port}）', route_status, upstream, tun, False)
    check('私网路由', private_route_status, args.private, tun, direct, upstream, address)
    forwarded = None
    if not args.local:
        if direct_to_upstream:
            forwarded = check('SOCKS5 上游转发', upstream_status, args.config, upstream, port, args.timeout,
                              loaded is False)
        else:   # never through a core that may be the fault
            print('[WARN] SOCKS5 上游转发：未探测：到上游的路由不对或无法核实（见上）')
    try:
        servers = nameservers()
    except OSError as error:
        print(f'[FAIL] 无法读取 resolv.conf：{error}')
        servers = []
        ok = False
    for server in servers:
        path = check('默认 DNS 路径', dns_path, server, tun, direct)
        if not args.local:
            # Every one a PASS: a WARN (None) on the core or what it loaded is no more certain than a FAIL.
            hint = STUCK_CORE if forwarded and path and tun_up and intact and filtered and running and loaded else ''
            check(f'DNS 应答 {server}', answer_status, server, args.timeout, hint)
    if not args.local:
        check('HTTPS', https_status, args.https_url, args.timeout)
        if args.udp:
            check('UDP', udp_status, args.udp, args.timeout)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
