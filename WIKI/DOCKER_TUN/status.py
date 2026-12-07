#!/usr/bin/python3 -I
"""Read-only diagnostics for a Docker TUN deployment."""

import argparse
import hashlib
import ipaddress
import json
import math
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import struct
import subprocess
import sys


HERE = Path(__file__).resolve()
LIBDIR = Path('/usr/local/lib/docker-tun')
IF_INET6 = Path('/proc/net/if_inet6')
LOADED = Path('/run/docker-tun.loaded')
CORE = Path('/usr/local/bin/sing-box')
# The kernel's socket tables, read instead of connecting: sshd -e logs every connection.
SOCKETS = (Path('/proc/net/tcp'), Path('/proc/net/tcp6'))
SSH_PORT = 22               # the container side of the published port
LISTEN = '0A'
DNS_QUESTION = b'\x07example\x03com\x00\x00\x01\x00\x01'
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
    sibling = HERE.with_name(name)
    return output([sys.executable, '-I', str(sibling if sibling.is_file() else LIBDIR / name),
                   *map(str, args)], 5)


def read_settings(config):
    tun, address, upstream, port = helper('config.py', config).split()
    return tun, address, upstream, port


def direct_networks():
    return tuple(map(ipaddress.IPv4Network, helper('policy.py', 'direct-cidrs').split()))


def tun_status(tun, address):
    interface, = ip_objects('addr', 'show', 'dev', tun)
    addresses = [f"{info['local']}/{info['prefixlen']}" for info in interface.get('addr_info', [])]
    if 'UP' not in interface.get('flags', []) or addresses != [address]:
        raise RuntimeError(f"{tun} flags={interface.get('flags', [])}, IPv4={addresses}，预期 UP 和 {address}")
    return f'{tun} UP {address}'


def exposed(info):
    """Whether somebody else than root may write the file."""
    return bool(info.st_uid or info.st_mode & 0o002 or info.st_mode & 0o020 and info.st_gid)


def files_status():
    """Root runs these: whoever else can change one of them, or the directory that holds the
    configuration, can run code as root. Each is taken as it is, never through a symbolic link."""
    paths = [*INSTALLED.values(), CORE, LIBDIR, INSTALLED['sing-box.json'].parent]
    links, loose = [], []
    for path in paths:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            links.append(str(path))
        elif exposed(info):
            loose.append(str(path))
    if links or loose:
        raise RuntimeError('；'.join(text for text in (
            links and '是符号链接：' + '、'.join(links), loose and '非 root 用户可以改写 ' + '、'.join(loose)) if text))
    return f'{len(paths)} 项只有 root 能改写'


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


def digest(path):
    hashed = hashlib.sha256()
    with path.open('rb') as file:
        for chunk in iter(lambda: file.read(1 << 20), b''):
            hashed.update(chunk)
    return hashed.hexdigest()


def loaded_status(config):
    """The configuration and, since 2026-12, the binary the core was started with, as the entrypoint recorded them."""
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
        raise RuntimeError(f'{"、".join(active)} 有 IPv6 地址，此部署只接管 IPv4')
    return '没有接口持有 IPv6 地址'


def route(target):
    selection, = ip_objects('route', 'get', target)
    return selection['dev'], str(selection.get('table', 'main'))


def route_status(target, tun, through_tun):
    device, table = route(target)
    detail = f'{target} dev {device} table {table}'
    if through_tun:
        if device != tun or table != '2022':
            raise RuntimeError(f'{detail}，预期经 {tun} 表 2022')
    elif device in (tun, 'lo') or table not in ('main', '254'):
        raise RuntimeError(f'{detail}，预期经 main 表和原网络接口')
    return detail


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
    device, table = route(server)
    detail = f'{server} dev {device} table {table}'
    if device == tun and table == '2022':
        return detail + '，进入 TUN DNS'
    if device == 'lo':
        resolver = 'Docker 内置 DNS' if server == '127.0.0.11' else '本地解析器'
        return Notice(f'{detail}，{resolver}代查，其上游路径未知')
    if table in ('main', '254') and any(addr in network for network in direct):
        return Notice(f'{detail}，局域网 DNS 直连，查询的域名不经代理')
    raise RuntimeError(f'{detail}，DNS 在预期路径之外')


def socks_status(upstream, port, timeout):
    with socket.create_connection((upstream, int(port)), timeout=timeout) as client:
        client.sendall(b'\x05\x01\x00')
        reply = b''
        while len(reply) < 2:  # the two bytes may arrive in separate segments
            chunk = client.recv(2 - len(reply))
            if not chunk:
                break
            reply += chunk
    if reply != b'\x05\x00':
        raise RuntimeError(f'{upstream}:{port} 没有接受无认证 SOCKS5（应答 {reply.hex() or "为空"}）')
    return f'{upstream}:{port} 接受无认证 SOCKS5'


def dns_answer(server, timeout):
    server = str(ipaddress.IPv4Address(server))
    transaction = secrets.token_bytes(2)
    query = transaction + struct.pack('!5H', 0x0100, 1, 0, 0, 0) + DNS_QUESTION
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(timeout)
        client.connect((server, 53))
        client.send(query)
        reply = client.recv(4096)
    if len(reply) < 12 or reply[:2] != transaction:
        raise ValueError('DNS 响应 ID 或长度异常')
    flags, questions, answers = struct.unpack_from('!3H', reply, 2)
    if not flags & 0x8000 or flags & 0x020f or questions != 1 or not answers:
        raise ValueError(f'DNS A 查询无有效应答，flags=0x{flags:04x} answers={answers}')
    return f'example.com A 有应答（{answers} 条记录）'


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


def udp_status(server, timeout):
    host, _, port = server.rpartition(':')
    transaction = secrets.token_bytes(12)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(timeout)
        client.connect((host, int(port)))
        client.send(struct.pack('!HHI', 0x0001, 0, STUN_COOKIE) + transaction)
        return f'{server} 看到的出口 {stun_mapped(client.recv(2048), transaction)}'


def fingerprint():
    """Short hashes of this deployment's files, to compare a container with a checkout."""
    checkout = HERE.with_name('config.py').is_file()
    for name, installed in INSTALLED.items():
        path = HERE.with_name(name) if checkout else installed
        print(hashlib.sha256(path.read_bytes()).hexdigest()[:12], name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=INSTALLED['sing-box.json'])
    parser.add_argument('--private', type=ipaddress.IPv4Address, default='192.168.1.1')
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
    try:
        tun, address, upstream, port = read_settings(args.config)
        direct = direct_networks()
    except (OSError, RuntimeError, ValueError) as error:
        print(f'[ERROR] 无法读取配置 {args.config}：{error}', file=sys.stderr)
        return 2

    ok = True

    def check(label, function, *values):
        nonlocal ok
        try:
            result = function(*values)
            print(f'[{"WARN" if isinstance(result, Notice) else "PASS"}] {label}：{result}')
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            print(f'[FAIL] {label}：{error}')
            ok = False

    check('TUN 接口', tun_status, tun, address)
    check('策略规则与防直连路由', policy_status, tun, upstream)
    check('IPv6', ipv6_status)
    check('核心配置', loaded_status, args.config)
    check('部署文件', files_status)
    check('SSH 服务', ssh_status)
    public = '1.1.1.1' if upstream == '8.8.8.8' else '8.8.8.8'
    check('公网路由', route_status, public, tun, True)
    check(f'SOCKS5 上游路由（端口 {port}）', route_status, upstream, tun, False)
    check('私网路由', route_status, args.private, tun, False)
    if not args.local:
        check('SOCKS5 上游握手', socks_status, upstream, port, args.timeout)
    try:
        servers = nameservers()
    except OSError as error:
        print(f'[FAIL] 无法读取 resolv.conf：{error}')
        servers = []
        ok = False
    for server in servers:
        check('默认 DNS 路径', dns_path, server, tun, direct)
        if not args.local:
            check(f'DNS 应答 {server}', dns_answer, server, args.timeout)
    if not args.local:
        check('HTTPS', https_status, args.https_url, args.timeout)
        if args.udp:
            check('UDP', udp_status, args.udp, args.timeout)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
