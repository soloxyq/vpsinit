#!/usr/bin/python3 -I
"""Read-only diagnostics for a Docker TUN deployment."""

import argparse
import ipaddress
import json
import math
from pathlib import Path
import secrets
import shutil
import socket
import struct
import subprocess
import sys


LOCAL_NETWORKS = tuple(map(ipaddress.IPv4Network, (
    '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '169.254.0.0/16',
)))
DNS_QUESTION = b'\x07example\x03com\x00\x00\x01\x00\x01'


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


def read_settings(config):
    sibling = Path(__file__).resolve().with_name('config.py')
    helper = sibling if sibling.is_file() else Path('/usr/local/lib/docker-tun/config.py')
    tun, address, upstream, port = output([sys.executable, '-I', str(helper), str(config)], 3).split()
    return tun, address, upstream, port


def tun_status(tun, address):
    interface, = ip_objects('addr', 'show', 'dev', tun)
    addresses = [f"{info['local']}/{info['prefixlen']}" for info in interface.get('addr_info', [])]
    if 'UP' not in interface.get('flags', []) or addresses != [address]:
        raise RuntimeError(f"{tun} flags={interface.get('flags', [])}, IPv4={addresses}，预期 UP 和 {address}")
    return f'{tun} UP {address}'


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


def dns_path(server, tun):
    addr = ipaddress.ip_address(server)
    if addr.version != 4:
        raise ValueError(f'{server} 是 IPv6 地址，此部署禁用 IPv6')
    device, table = route(server)
    detail = f'{server} dev {device} table {table}'
    if device == tun and table == '2022':
        return detail + '，进入 TUN DNS'
    if device == 'lo':
        resolver = 'Docker 内置 DNS' if server == '127.0.0.11' else '本地解析器'
        return f'{detail}，{resolver}代查，其上游路径未知'
    if table in ('main', '254') and any(addr in network for network in LOCAL_NETWORKS):
        return detail + '，局域网 DNS 直连'
    raise RuntimeError(f'{detail}，DNS 在预期路径之外')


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=Path('/etc/sing-box/docker-tun.json'))
    parser.add_argument('--private', type=ipaddress.IPv4Address, default='192.168.1.1')
    parser.add_argument('--https-url', default='https://api.ipify.org')
    parser.add_argument('--timeout', type=float, default=5, help='每个联网探测的超时秒数（1–30）')
    args = parser.parse_args()
    if not math.isfinite(args.timeout) or not 1 <= args.timeout <= 30:
        parser.error('--timeout 必须在 1 到 30 秒之间')
    for tool in ('ip', 'curl'):
        if not shutil.which(tool):
            print(f'[ERROR] 找不到 {tool}', file=sys.stderr)
            return 2
    try:
        tun, address, upstream, port = read_settings(args.config)
    except (OSError, RuntimeError, ValueError) as error:
        print(f'[ERROR] 无法读取配置 {args.config}：{error}', file=sys.stderr)
        return 2

    ok = True

    def check(label, function, *values):
        nonlocal ok
        try:
            print(f'[PASS] {label}：{function(*values)}')
        except (OSError, RuntimeError, ValueError, KeyError) as error:
            print(f'[FAIL] {label}：{error}')
            ok = False

    check('TUN 接口', tun_status, tun, address)
    public = '1.1.1.1' if upstream == '8.8.8.8' else '8.8.8.8'
    check('公网路由', route_status, public, tun, True)
    check(f'SOCKS5 上游路由（端口 {port}）', route_status, upstream, tun, False)
    check('私网路由', route_status, args.private, tun, False)
    try:
        servers = nameservers()
    except OSError as error:
        print(f'[FAIL] 无法读取 resolv.conf：{error}')
        servers = []
        ok = False
    for server in servers:
        check('默认 DNS 路径', dns_path, server, tun)
        check(f'DNS 应答 {server}', dns_answer, server, args.timeout)
    check('HTTPS', https_status, args.https_url, args.timeout)
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
