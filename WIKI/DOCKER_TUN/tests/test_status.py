"""Offline tests of docker-tun-status. No commands or network; the live host is never read."""

import ast
import base64
import contextlib
import hashlib
import io
import itertools
import json
from pathlib import Path
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import status


TUN = 'sing-tun0'
REAL_UPSTREAM = status.upstream_status
TEMPLATE = Path(status.__file__).with_name('sing-box.json')
DOH = ('1.1.1.1', 443, 'cloudflare-dns.com', '/dns-query', True)
OK_CONNECT = b'\x05\x00\x00\x01' + bytes(4) + b'\x00\x00'
# A CONNECT that succeeded, with a bound address of each type: IPv6, a name, an empty name.
BOUND = (b'\x05\x00\x00\x04' + bytes(16) + b'\x01\xbb', b'\x05\x00\x00\x03\x0bexample.net\x01\xbb',
         b'\x05\x00\x00\x03\x00\x01\xbb')
START = '777'
DIRECT = status.ipaddress.ip_network('192.168.0.0/16'), status.ipaddress.ip_network('10.0.0.0/8')
TRANSACTION = b'0123456789ab'
HEADER = '   sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n'


def listener(local, uid, state='0A'):
    return f'   0: {local} 00000000:0000 {state} 00000000:00000000 00:00000000 00000000  {uid:>4}        0 4242 1 0 100 0 0 10 0\n'


def stun(*attributes, kind=0x0101, transaction=TRANSACTION, cookie=status.STUN_COOKIE):
    body = b''.join(struct.pack('!HH', number, len(value)) + value + b'\0' * (-len(value) % 4)
                    for number, value in attributes)
    return struct.pack('!HHI', kind, len(body), cookie) + transaction + body


def mapped(address, family=1):
    number = int(status.ipaddress.IPv4Address(address)) ^ status.STUN_COOKIE
    return 0x0020, struct.pack('!BBHI', 0, family, 0, number)


def process(root, pid, argv, start=START, state='S', no_new_privs='1',
            uid='990\t990\t990\t990', gid='990\t990\t990\t990', groups='', caps=None):
    """A process as /proc shows it: stat with its start time (field 22), cmdline and status."""
    base = root / str(pid)
    base.mkdir(parents=True, exist_ok=True)
    (base / 'stat').write_text(f'{pid} (sing box) {state} ' + ' '.join(['0'] * 18 + [start] + ['0'] * 30) + '\n')
    (base / 'cmdline').write_bytes(b'\0'.join(map(str.encode, argv)) + b'\0')
    masks = dict.fromkeys(('CapInh', 'CapPrm', 'CapEff', 'CapBnd', 'CapAmb'), 0x1000)
    masks.update(caps or {})
    # As the kernel writes it: tabs, a blank after each group (none here), and hexadecimal capability masks.
    (base / 'status').write_text(f'Name:\tsing-box\nUid:\t{uid}\nGid:\t{gid}\nGroups:\t{groups}\n'
                                 f'NoNewPrivs:\t{no_new_privs}\n' +
                                 ''.join(f'{key}:\t{value:016x}\n' for key, value in masks.items()))


class FakeDevice:
    """/dev/net/tun as stat shows it: a character device of this mode, owner and group."""

    def __init__(self, mode, owner, group):
        self.info = types.SimpleNamespace(st_mode=0o020000 | mode, st_uid=owner, st_gid=group)

    def stat(self):
        return self.info

    def __str__(self):
        return '/dev/net/tun'


def doh_answer(query, rcode=0, answers=1, status_line=b'200 OK', records=None):
    """A DoH response to query, as an HTTP/1.1 server sends it."""
    record = b'\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04\x5d\xb8\xd7\x0e'
    body = (query[:2] + struct.pack('!5H', 0x8180 | rcode, 1, answers, 0, 0) + query[12:]
            + record * (answers if records is None else records))
    return b'HTTP/1.1 ' + status_line + b'\r\nContent-Type: application/dns-message\r\n\r\n' + body


def parsed(request):
    """Request line, headers by lower-case name, and body of an HTTP request."""
    head, _, body = request.partition(b'\r\n\r\n')
    line, *fields = head.decode('latin-1').split('\r\n')
    return line, {name.strip().lower(): value.strip() for name, _, value in (f.partition(':') for f in fields)}, body


def answer_post(request, reply=doh_answer):
    """What an upstream that takes nothing but a DoH POST, as sing-box 1.14.4 sends it, answers to request."""
    line, headers, body = parsed(request)
    if (line.split(' ')[0] != 'POST' or headers.get('content-type') != 'application/dns-message'
            or headers.get('content-length') != str(len(body))):
        return b'HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\n\r\n'
    return reply(body) if callable(reply) else reply


class StatusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / 'docker-tun.json'
        self.config.write_text('{}')
        self.core = self.root / 'sing-box'
        self.core.write_bytes(b'core')
        self.loaded = self.root / 'loaded'
        self.loaded.write_text(hashlib.sha256(b'{}').hexdigest() + '\n' + hashlib.sha256(b'core').hexdigest() + '\n')
        self.tcp, self.tcp6 = self.root / 'tcp', self.root / 'tcp6'
        self.tcp.write_text(HEADER + listener('00000000:0016', 0))
        self.tcp6.write_text(HEADER)
        self.if_inet6 = self.root / 'if_inet6'
        self.routes = {'8.8.8.8': (TUN, '2022'), '192.168.5.34': ('eth0', None), '192.168.1.1': ('eth0', None)}
        self.link = {'flags': ['UP'], 'addr_info': [{'local': '172.31.255.1', 'prefixlen': 30}]}
        self.audit = None
        self.egress = None
        self.servers = ['8.8.8.8']
        self.files = 'all owned by root'
        self.network = []
        self.proc = self.root / 'proc'
        process(self.proc, 4242, [str(self.core), 'run', '-c', 'stdin'])
        self.state = self.root / 'state'
        self.state.write_text(f'ready 4242 {START}\n')
        self.tun_device = self.root / 'tun'       # as on a host with udev's rule: everybody may open it
        self.tun_device.touch()
        self.tun_device.chmod(0o666)
        for target, name, value in (
                (status, 'output', self.output), (status, 'LOADED', self.loaded), (status, 'CORE', self.core),
                (status, 'STATE', self.state), (status, 'PROC', self.proc), (status, 'TUN_DEVICE', self.tun_device),
                (status, 'SOCKETS', (self.tcp, self.tcp6)),
                (status, 'IF_INET6', self.if_inet6), (status, 'nameservers', lambda: self.servers),
                (status, 'dns_answer', self.probe('dns')), (status, 'https_status', self.probe('https')),
                (status, 'upstream_status', self.probe('forward')), (status, 'udp_status', self.probe('udp')),
                (status, 'files_status', self.owners),
                (status.os, 'geteuid', lambda: 0),            # as the HEALTHCHECK and docker exec run it
                (status.shutil, 'which', lambda tool: tool)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def probe(self, name):
        def record(*args):
            self.network.append(name)
            return name
        return record

    def fails(self, name, error):
        def record(*args):
            self.network.append(name)
            raise error
        return record

    def owners(self):
        if isinstance(self.files, Exception):
            raise self.files
        return self.files

    def output(self, argv, timeout):
        if argv[:3] == ['ip', '-j', '-4']:
            if argv[3] == 'addr':
                return json.dumps([self.link])
            if isinstance(self.routes[argv[5]], Exception):
                raise self.routes[argv[5]]
            device, table = self.routes[argv[5]]
            return json.dumps([{'dev': device, **({'table': table} if table else {})}])
        self.assertEqual(argv[:2], [sys.executable, '-I'])
        name, *args = Path(argv[2]).name, *argv[3:]
        if name == 'config.py':
            return f'{TUN} 172.31.255.1/30 192.168.5.34 4066'
        if args == ['direct-cidrs']:
            return '192.168.0.0/16 10.0.0.0/8'
        if args == ['egress', TUN, '192.168.5.34']:
            if self.egress:
                raise RuntimeError(self.egress)
            return 'filtered'
        self.assertEqual(args, ['audit', TUN, '192.168.5.34'])
        if self.audit:
            raise RuntimeError(self.audit)
        return 'intact'

    def run_main(self, *args):
        text = io.StringIO()
        with mock.patch.object(sys, 'argv', ['status', '--config', str(self.config), *args]), \
                contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            code = status.main()
        return code, text.getvalue()

    def test_healthy(self):
        code, text = self.run_main()
        self.assertEqual(code, 0, text)
        self.assertEqual(self.network, ['forward', 'dns', 'https'])
        self.assertNotIn('[FAIL]', text)
        self.assertNotIn('[WARN]', text)
        self.assertIn('[PASS] 核心进程：PID 4242 在运行，以 docker-tun-core（UID 990）运行', text)
        self.assertIn('[PASS] 出站过滤：filtered', text)

    def test_local_sends_nothing(self):
        code, text = self.run_main('--local', '--udp')
        self.assertEqual((code, self.network), (0, []), text)

    def test_private_route_uses_the_current_direct_ranges_unless_overridden(self):
        self.routes.update({'10.20.0.1': ('eth0', None), '10.20.0.9': ('eth0', None),
                            '192.168.1.1': (TUN, '2022')})
        direct = (status.ipaddress.IPv4Network('10.20.0.0/24'),)
        with mock.patch.object(status, 'direct_networks', return_value=direct):
            for args, expected in (([], '10.20.0.1'), (['--private', '10.20.0.9'], '10.20.0.9')):
                with self.subTest(args=args):
                    code, text = self.run_main('--local', *args)
                    self.assertEqual((code, self.network), (0, []), text)
                    self.assertIn(f'[PASS] 私网路由：{expected} dev eth0 table main', text)
            self.assertEqual(self.run_main('--local', '--private', '192.168.1.1')[0], 1)
        with mock.patch.object(status, 'direct_networks', return_value=()):
            code, text = self.run_main('--local')
            self.assertEqual(code, 0, text)
            self.assertIn('[WARN] 私网路由', text)

    def test_untrusted_deployment_stops_before_invoking_the_helpers(self):
        self.files = RuntimeError('loose')
        with mock.patch.object(status, 'helper', side_effect=AssertionError('unsafe helper')):
            code, text = self.run_main()
        self.assertEqual((code, self.network), (1, []), text)
        self.assertIn('[FAIL] 部署文件：loose', text)

    def test_udp_on_request(self):
        self.assertEqual(self.run_main('--udp')[0], 0)
        self.assertEqual(self.network[-1], 'udp')

    def test_every_local_fault_fails_even_without_probes(self):
        def audit():
            self.audit = 'missing unreachable default in table 2022'
        faults = {
            'policy': audit,
            'public route': lambda: self.routes.update({'8.8.8.8': ('eth0', None), '1.1.1.1': (TUN, '2022')})
            or setattr(self, 'servers', ['1.1.1.1']),           # the resolver's own path stays right
            'upstream route': lambda: self.routes.update({'192.168.5.34': (TUN, '2022')}),
            'private route': lambda: self.routes.update({'192.168.1.1': (TUN, '2022')}),
            'link down': lambda: self.link.update(flags=[]),
            'address': lambda: self.link.update(addr_info=[]),
            'ipv6': lambda: self.if_inet6.write_text('fe80 02 40 20 80     eth0\n'),
            'config': lambda: self.config.write_text('{"changed": 1}'),
            'file owner': lambda: setattr(self, 'files', RuntimeError('loose')),
            'core replaced': lambda: self.core.write_bytes(b'another core'),
            'no sshd': lambda: self.tcp.write_text(HEADER),
            'sshd only connected': lambda: self.tcp.write_text(HEADER + listener('0200A8C0:0016', 0, '01')),
            'someone else on 22': lambda: self.tcp6.write_text(HEADER + listener('0' * 32 + ':0016', 1007)),
            'missing file': lambda: setattr(self, 'files', FileNotFoundError('policy.py')),
            'core down': lambda: self.state.write_text('down 1 3 check -\n'),
            'core starting': lambda: self.state.write_text('starting\n'),
            'core gone': lambda: process(self.proc, 4242, [str(self.core), 'run'], start='778'),
            'core with more privilege': lambda: process(self.proc, 4242, [str(self.core), 'run'],
                                                        caps={'CapBnd': 0x1ffffffffff}),
            'core as root': lambda: process(self.proc, 4242, [str(self.core), 'run'], uid='0\t0\t0\t0'),
            'egress filter': lambda: setattr(self, 'egress', 'OUTPUT does not jump to docker-tun-egress first'),
            'public route refused': lambda: self.routes.update(
                {'8.8.8.8': RuntimeError('RTNETLINK answers: No route to host'), '1.1.1.1': (TUN, '2022')})
            or setattr(self, 'servers', ['1.1.1.1']),
        }
        for name, fault in faults.items():
            with self.subTest(fault=name):
                self.doCleanups()
                self.setUp()
                fault()
                code, text = self.run_main('--local')
                self.assertEqual(code, 1, text)
                self.assertIn('[FAIL]', text)

    def test_ipv6_on_loopback_only_is_fine(self):
        self.if_inet6.write_text('00000000000000000000000000000001 01 80 10 80       lo\n')
        self.assertEqual(self.run_main('--local')[0], 0)

    def test_older_entrypoint_is_a_notice(self):
        self.loaded.unlink()
        self.state.unlink()
        code, text = self.run_main('--local')
        self.assertEqual(code, 0)
        self.assertIn('[WARN] 核心配置', text)
        self.assertIn('[WARN] 核心进程', text)

    def test_what_is_said_of_the_core(self):
        now = int(time.time())
        for line, said in (
                (f'down {now + 20} 3 check -', '核心没有运行：sing-box check 没有通过（配置不被接受，或者核心二进制缺失、损坏）；连续第 3 次，约 20 秒后再启动'),
                (f'down {now - 5} 1 exited 0', '核心没有运行：运行中退出（状态 0）；连续第 1 次，马上再启动'),
                (f'down {now + 2} 2 config -', '与网络冲突'),
                (f'down {now + 2} 2 tun -', '没有建好 TUN，或者在那之前就退出了；连续第 2 次'),
                ('starting', '核心正在启动'),
                ('ready 4242 778', '已经退出'),
                ('ready 4243 777', '已经退出'),
                ('down soon', '无法识别'),
                ('down soon 1 check -', '无法识别'),
                ('ready ../1 777', '无法识别'),
                ('ready 4242 nope', '无法识别'),
                ('', '无法识别')):
            with self.subTest(line=line):
                self.state.write_text(line + '\n')
                with self.assertRaisesRegex(RuntimeError, said):
                    status.core_status()
        for argv, kind, said in (([str(self.core), 'check'], 'S', '已经不是'), (['/bin/sleep', 'run'], 'S', '已经不是'),
                                 ([], 'Z', '刚退出')):
            with self.subTest(argv=argv):
                process(self.proc, 4242, argv, state=kind)
                self.state.write_text(f'ready 4242 {START}\n')
                with self.assertRaisesRegex(RuntimeError, said):
                    status.core_status()
        process(self.proc, 4242, [str(self.core), 'run'], state='R')
        (self.proc / '4242/cmdline').write_bytes(b'')       # do_exit() cleared mm before setting Z
        with self.assertRaisesRegex(RuntimeError, '刚退出'):
            status.core_status()
        process(self.proc, 4242, [str(self.core), 'run'], no_new_privs='0')
        with self.assertRaisesRegex(RuntimeError, 'NoNewPrivs=0'):
            status.core_status()
        process(self.proc, 4242, [str(self.core), 'run'])
        self.assertIn('只有 NET_ADMIN，带 no_new_privs', status.core_status())
        for key in ('CapInh', 'CapPrm', 'CapEff', 'CapBnd', 'CapAmb'):
            with self.subTest(extra_raw_in=key):
                process(self.proc, 4242, [str(self.core), 'run'], caps={key: 0x3000})
                with self.assertRaisesRegex(RuntimeError, f'{key}=0x3000'):
                    status.core_status()
        process(self.proc, 4242, [str(self.core), 'run'], caps={'CapEff': 0})
        self.assertIn('CapEff=0x0', status.core_status())
        for name, fields, said in (
                ('root', {'uid': '0\t0\t0\t0', 'gid': '0\t0\t0\t0'}, 'Uid=0 0 0 0，Gid=0 0 0 0，附加组=无'),
                ('root kept as the saved UID', {'uid': '990\t990\t0\t990'}, 'Uid=990 990 0 990'),
                ('root as the file system UID', {'uid': '990\t990\t990\t0'}, 'Uid=990 990 990 0'),
                ('the group of root', {'gid': '990\t0\t990\t990'}, 'Gid=990 0 990 990'),
                ('a supplementary group', {'groups': '0 '}, '附加组=0'),
                ('another account', {'uid': '991\t991\t991\t991'}, 'Uid=991 991 991 991')):
            with self.subTest(credentials=name):
                process(self.proc, 4242, [str(self.core), 'run'], **fields)
                expected = f'不是以 docker-tun-core（UID、GID 990）运行.*{said}'
                with self.assertRaisesRegex(RuntimeError, expected):
                    status.core_status()
        # Capabilities it holds, not only those it could get back.
        process(self.proc, 4242, [str(self.core), 'run'], caps={'CapPrm': 0x201000})
        with self.assertRaisesRegex(RuntimeError, 'CapPrm=0x201000'):
            status.core_status()

    def test_a_tun_device_that_the_core_may_not_open_is_named(self):
        for mode, owner, group, said in (
                (0o600, 0, 0, '：/dev/net/tun 是 crw-------（属主 0、属组 0），核心以 UID 990 打不开它'),
                # Only the bits that apply to UID 990 count: the owner's, else the group's, else the others'.
                (0o660, 0, 0, '是 crw-rw----'), (0o646, 0, 990, '是 crw-r--rw-'), (0o066, 990, 0, '是 c---rw-rw-'),
                (0o664, 0, 0, '是 crw-rw-r--'), (0o662, 0, 0, '是 crw-rw--w-'),     # both bits, read and write
                (0o666, 0, 0, '在那之前就退出了；'), (0o660, 0, 990, '在那之前就退出了；'),
                (0o600, 990, 0, '在那之前就退出了；')):
            with self.subTest(mode=oct(mode), owner=owner, group=group), \
                    mock.patch.object(status, 'TUN_DEVICE', FakeDevice(mode, owner, group)):
                self.state.write_text(f'down {int(time.time()) + 4} 1 tun -\n')
                with self.assertRaisesRegex(RuntimeError, said):
                    status.core_status()
                # Another step says nothing of it.
                self.state.write_text(f'down {int(time.time()) + 4} 1 check -\n')
                with self.assertRaises(RuntimeError) as caught:
                    status.core_status()
                self.assertNotIn('打不开', str(caught.exception))

    def test_record_of_a_core_that_is_down_is_not_held_against_it(self):
        self.state.write_text(f'down {int(time.time()) + 8} 1 exited 1\n')
        self.config.write_text('{"changed": 1}')            # would fail while the core runs
        for has_record in (True, False):                    # False: failed on the very first start before step=record
            with self.subTest(has_record=has_record):
                if not has_record:
                    self.loaded.unlink()
                code, text = self.run_main('--local')
                self.assertEqual(code, 1, text)
                self.assertIn('[FAIL] 核心进程：核心没有运行', text)
                self.assertIn('[WARN] 核心配置：核心没有在运行', text)

    def test_record_of_an_entrypoint_without_the_binary(self):
        self.loaded.write_text(hashlib.sha256(b'{}').hexdigest() + '\n')
        self.core.write_bytes(b'another core')          # cannot be told, and is not held against it
        code, text = self.run_main('--local')
        self.assertEqual(code, 0, text)
        self.assertIn('没有记录二进制', text)

    def test_sshd_on_either_family_and_other_ports_are_ignored(self):
        for tcp, tcp6 in ((HEADER, HEADER + listener('0' * 32 + ':0016', 0)),
                          (HEADER + listener('00000000:0050', 1007) + listener('0100007F:0016', 0), HEADER)):
            with self.subTest(tcp=tcp, tcp6=tcp6):
                self.tcp.write_text(tcp)
                self.tcp6.write_text(tcp6)
                self.assertEqual(status.ssh_status(), 'root 在端口 22 监听')
        self.tcp6.unlink()
        self.assertEqual(status.ssh_status(), 'root 在端口 22 监听')


    def test_dns_paths(self):
        self.routes.update({'127.0.0.11': ('lo', 'local'), '192.168.1.9': ('eth0', None),
                            '9.9.9.9': ('eth0', None)})
        for server, notice in (('8.8.8.8', False), ('127.0.0.11', True), ('192.168.1.9', True)):
            with self.subTest(server=server):
                self.assertEqual(isinstance(status.dns_path(server, TUN, DIRECT), status.Notice), notice)
        for server in ('9.9.9.9', '2001:db8::1'):
            with self.subTest(server=server), self.assertRaises((RuntimeError, ValueError)):
                status.dns_path(server, TUN, DIRECT)
        self.servers = ['192.168.1.9']
        code, text = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn('[WARN] 默认 DNS 路径', text)

    def test_what_the_kernel_does_with_public_traffic_is_named(self):
        for answer, said in (
                (RuntimeError('RTNETLINK answers: No route to host'), '8.8.8.8 被拒（内核：No route to host）：表 2022 没有 TUN 路由，没绑定网卡的连接不会直连（强绑网卡的见「出站过滤」）'),
                (RuntimeError('RTNETLINK answers: Network is unreachable'), '8.8.8.8 没有任何路由（内核：Network is unreachable），不会直连'),
                (RuntimeError('ip 超过 3s'), '无法核实 8.8.8.8 的去向：ip 超过 3s'),
                (('eth0', None), '8.8.8.8 dev eth0 table main：没绑定网卡的公网连接会从 eth0 直连，不经 sing-tun0'),
                (('lo', 'local'), '8.8.8.8 dev lo table local，预期经 sing-tun0 表 2022'),
                ((TUN, None), '8.8.8.8 dev sing-tun0 table main，预期经 sing-tun0 表 2022')):
            with self.subTest(answer=answer):
                self.routes['8.8.8.8'] = answer
                with self.assertRaises(RuntimeError) as caught:
                    status.route_status('8.8.8.8', TUN, True)
                self.assertEqual(str(caught.exception), said)
                if answer == ('lo', 'local'):
                    self.assertIsInstance(status.dns_path('8.8.8.8', TUN, DIRECT), status.Notice)
                    continue
                with self.assertRaises(RuntimeError) as caught:
                    status.dns_path('8.8.8.8', TUN, DIRECT)
                if isinstance(answer, Exception):
                    self.assertEqual(str(caught.exception), said)
                elif answer[0] == 'eth0':
                    self.assertEqual(str(caught.exception), '8.8.8.8 dev eth0 table main：DNS 查询会从 eth0 直连，不经 sing-tun0')
                else:
                    self.assertIn('预期路径之外', str(caught.exception))
        self.if_inet6.write_text('fe80 02 40 20 80     eth0\n')
        with self.assertRaisesRegex(RuntimeError, '公网 IPv6 可能直连'):
            status.ipv6_status()

    def test_upstream_is_probed_only_off_the_tun(self):
        for answer in ((TUN, '2022'), RuntimeError('RTNETLINK answers: No route to host')):
            with self.subTest(answer=answer):
                self.network.clear()
                self.routes['192.168.5.34'] = answer
                code, text = self.run_main()
                self.assertEqual(code, 1, text)
                self.assertIn('[WARN] SOCKS5 上游转发：未探测：到上游的路由不对或无法核实（见上）', text)
                self.assertNotIn('forward', self.network)

    def test_a_stale_configuration_is_probed_as_such(self):
        calls = []
        with mock.patch.object(status, 'upstream_status', lambda *args: calls.append(args) or 'probed'):
            self.run_main()
            self.config.write_text('{"changed": 1}')
            self.run_main()
        self.assertEqual([call[-1] for call in calls], [False, True])

    def test_a_stuck_core_is_told_from_the_upstream(self):
        timeout = socket.timeout('timed out')
        routed_elsewhere = json.loads(TEMPLATE.read_text())
        routed_elsewhere['dns']['rules'] = [{'domain': ['example.com'], 'server': 'other-doh'}]
        custom_headers = json.loads(TEMPLATE.read_text())
        custom_headers['dns']['servers'][0]['headers'] = {'Authorization': 'Bearer token'}
        cases = {
            'hint': ({}, True),
            'resolver on loopback': ({'servers': ['127.0.0.11'], 'route': ('127.0.0.11', ('lo', 'local'))}, False),
            'upstream failing': ({'forward': status.StageError('tls', 'TLS 失败')}, False),
            'upstream greeting only': ({'forward': status.Notice('只验证了握手')}, False),
            'tun down': ({'link': {'flags': []}}, False),
            'policy broken': ({'audit': 'missing rule 110'}, False),
            # The filter could be what drops the queries on the TUN, and not seen is not confirmed.
            'egress filter broken': ({'egress': 'chain docker-tun-egress holds [-j DROP]'}, False),
            'egress filter not seen': ({'non-root': True}, False),
            'core down': ({'state': 'down 1 1 exited 1\n'}, False),
            # A WARN is no confirmation: an older entrypoint records neither, and the core may be anything.
            'core not recorded': ({'remove': 'state'}, False),
            'load not recorded': ({'remove': 'loaded'}, False),
            'config changed': ({'config': '{"changed": 1}'}, False),
            'dns.rules may pick another endpoint': ({'real_config': json.dumps(routed_elsewhere)}, False),
            'custom DoH headers': ({'real_config': json.dumps(custom_headers)}, False),
        }
        for name, (change, hinted) in cases.items():
            with self.subTest(case=name):
                self.doCleanups()
                self.setUp()
                if 'servers' in change:
                    self.servers = change['servers']
                    self.routes[change['route'][0]] = change['route'][1]
                if 'link' in change:
                    self.link.update(change['link'])
                if 'state' in change:
                    self.state.write_text(change['state'])
                if 'remove' in change:
                    getattr(self, change['remove']).unlink()
                if 'config' in change:
                    self.config.write_text(change['config'])
                if 'real_config' in change:
                    raw = change['real_config'].encode()
                    self.config.write_bytes(raw)
                    self.loaded.write_text(
                        hashlib.sha256(raw).hexdigest() + '\n' + hashlib.sha256(b'core').hexdigest() + '\n')
                    with mock.patch.object(status, 'upstream_status', REAL_UPSTREAM), \
                            mock.patch.object(status, 'forwarding_status', return_value='probed'), \
                            mock.patch.object(status, 'dns_answer', self.fails('dns', timeout)):
                        code, text = self.run_main()
                else:
                    self.audit = change.get('audit')
                    self.egress = change.get('egress')
                    if change.get('non-root'):
                        patch = mock.patch.object(status.os, 'geteuid', lambda: 1007)
                        patch.start()
                        self.addCleanup(patch.stop)
                    forward = change.get('forward', 'probed')
                    probe = self.fails('forward', forward) if isinstance(forward, Exception) else lambda *a: forward
                    with mock.patch.object(status, 'upstream_status', probe), \
                            mock.patch.object(status, 'dns_answer', self.fails('dns', timeout)):
                        code, text = self.run_main()
                self.assertEqual(code, 1, text)
                line, = [line for line in text.splitlines() if line.startswith('[FAIL] DNS 应答')]
                self.assertEqual(status.STUCK_CORE in line, hinted, line)

    def test_public_probe_is_not_the_upstream_itself(self):
        self.routes.update({'8.8.8.8': ('eth0', None), '1.1.1.1': (TUN, '2022')})
        self.servers = ['1.1.1.1']
        with mock.patch.object(status, 'read_settings', return_value=(TUN, '172.31.255.1/30', '8.8.8.8', '1080')), \
                mock.patch.object(status, 'policy_status', return_value='intact'), \
                mock.patch.object(status, 'egress_status', return_value='filtered'):
            code, text = self.run_main('--local')
        self.assertEqual(code, 0, text)
        self.assertIn('公网路由：1.1.1.1 dev', text)

    def test_egress_filter_is_read_by_root_alone(self):
        code, text = self.run_main('--local')
        self.assertEqual(code, 0, text)
        self.assertIn('[PASS] 出站过滤：filtered\n', text)
        self.egress = 'missing chain docker-tun-egress'
        code, text = self.run_main('--local')
        self.assertEqual(code, 1, text)
        self.assertIn('[FAIL] 出站过滤：missing chain docker-tun-egress\n', text)
        # Another user cannot read the rules (iptables needs CAP_NET_ADMIN): no helper, a notice, and exit 0.
        with mock.patch.object(status.os, 'geteuid', lambda: 1007), \
                mock.patch.object(status, 'helper', side_effect=AssertionError('run as another user')) as helper:
            self.assertIsInstance(status.egress_status(TUN, '192.168.5.34'), status.Notice)
        helper.assert_not_called()
        self.egress = None
        with mock.patch.object(status.os, 'geteuid', lambda: 1007):
            code, text = self.run_main('--local')
        self.assertEqual(code, 0, text)
        self.assertIn('[WARN] 出站过滤：只有 root 读得出 iptables 规则', text)

    def test_unusable_configuration_is_exit_2(self):
        with mock.patch.object(status, 'read_settings', side_effect=RuntimeError('bad')):
            self.assertEqual(self.run_main('--local')[0], 2)

    def test_udp_endpoint_is_checked_before_anything_runs(self):
        for endpoint in ('stun.example', '192.0.2.1', ':3478', 'host:', 'host:0', 'host:65536', 'host:+80',
                         'a:b:80', 'a b:80', 'host:80 ', ''):
            with self.subTest(endpoint=endpoint), self.assertRaises(SystemExit) as exit:
                self.run_main('--udp', endpoint)
            self.assertEqual((exit.exception.code, self.network), (2, []))
        for endpoint in ('stun.example:1', '192.0.2.1:65535'):
            with self.subTest(endpoint=endpoint):
                self.assertEqual(self.run_main('--udp', endpoint)[0], 0)

    def test_stun_reply(self):
        self.assertEqual(status.stun_mapped(stun((0x8022, b'abc'), mapped('203.0.113.9')), TRANSACTION), '203.0.113.9')
        for reply in (b'', stun(mapped('203.0.113.9'), kind=0x0111), stun(mapped('203.0.113.9'), cookie=1),
                      stun(mapped('203.0.113.9'), transaction=b'x' * 12), stun(), stun(mapped('203.0.113.9', family=2)),
                      stun(mapped('203.0.113.9'))[:-1], stun(mapped('203.0.113.9')) + b'x', stun((0x0020, b'\0\1'))):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                status.stun_mapped(reply, TRANSACTION)

    def test_fingerprint_of_this_checkout(self):
        code, text = self.run_main('--fingerprint')
        self.assertEqual(code, 0)
        root = Path(status.__file__).parent
        self.assertEqual(text.split(), [word for name in status.INSTALLED for word in
                                        (hashlib.sha256((root / name).read_bytes()).hexdigest()[:12], name)])


class ProbeTests(unittest.TestCase):
    def test_private_probe_uses_only_suitable_addresses(self):
        for cidrs, expected in (
                (['10.0.0.0/8', '192.168.0.0/16'], '192.168.1.1'),
                (['127.0.0.0/8', '224.0.0.0/24', '10.0.0.0/30'], '10.0.0.2'),
                (['10.0.0.0/31'], '10.0.0.0'),
                (['10.0.0.2/32'], '10.0.0.2'),
                (['10.0.0.1/32', '172.31.255.0/30', '224.0.0.0/4'], None)):
            with self.subTest(cidrs=cidrs), mock.patch.object(
                    status, 'ip_objects',
                    return_value=[{'addr_info': [{'local': '172.31.255.1'}]}]):
                address = status.private_probe(tuple(map(status.ipaddress.IPv4Network, cidrs)),
                                               '10.0.0.1', '172.31.255.1/30')
                self.assertEqual(str(address) if address else None, expected)

    def test_both_socket_tables_are_read(self):
        # sshd may listen on an IPv6 socket only ("ListenAddress ::"), which /proc/net/tcp does not list.
        self.assertEqual(status.SOCKETS, (Path('/proc/net/tcp'), Path('/proc/net/tcp6')))

    def test_files_that_only_root_may_write(self):
        # On a file with a POSIX ACL the group bits are the ACL mask even if the group is root.
        for uid, gid, mode, exposed in ((0, 0, 0o644, False), (0, 0, 0o755, False), (0, 0, 0o664, True),
                                        (0, 1007, 0o644, False), (0, 1007, 0o664, True), (1007, 0, 0o644, True),
                                        (0, 0, 0o646, True), (1007, 1007, 0o600, True)):
            with self.subTest(uid=uid, gid=gid, mode=oct(mode)):
                info = types.SimpleNamespace(st_uid=uid, st_gid=gid, st_mode=0o100000 | mode)
                self.assertEqual(status.exposed(info), exposed)

    def test_every_file_that_root_runs_is_looked_at(self):
        files = {*status.INSTALLED.values(), status.CORE}
        paths = files | {parent for path in files for parent in path.parents}

        def inspect(path):
            self.assertNotIn(bad, path.parents, 'followed an untrusted directory')
            seen.add(path)
            mode = 0o100755 if path in files else 0o040755
            if path == bad:
                return info
            return types.SimpleNamespace(st_uid=0, st_gid=0, st_mode=mode)

        bad, seen = None, set()
        with mock.patch.object(Path, 'lstat', inspect):
            self.assertEqual(status.files_status(), f'{len(paths)} 项部署文件与上级目录只有 root 能改写')
            self.assertEqual(seen, paths)
            for bad in paths:
                mode = 0o100755 if bad in files else 0o040755
                for uid, gid, bits, said in ((1007, 1007, mode, 'root'), (0, 0, 0o120777, '符号链接'),
                                             (0, 0, mode | 0o020, 'ACL'), (0, 50, mode | 0o2020, 'ACL'),
                                             (0, 0, 0o010600, '类型异常')):
                    info = types.SimpleNamespace(st_uid=uid, st_gid=gid, st_mode=bits)
                    with self.subTest(path=bad, mode=oct(bits), uid=uid, gid=gid), \
                            self.assertRaisesRegex(RuntimeError, f'{said}.*{bad}$'):
                        status.files_status()

    def test_timeout_is_an_ordinary_failure(self):
        with mock.patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('ip', 3)):
            with self.assertRaises(RuntimeError):
                status.output(['ip'], 3)

    def test_udp_exit_is_held_against_the_https_exit(self):
        reply = stun(mapped('203.0.113.9'))
        resolved = [(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP, '', ('192.0.2.53', 3478))]
        for seen, kind, said in (('203.0.113.9', str, '与 HTTPS 出口相同'),
                                 ('198.51.100.4', status.Notice, 'HTTPS 出口却是 198.51.100.4'),
                                 (RuntimeError('curl: (28) timed out'), status.Notice, '无法与 HTTPS 出口比较'),
                                 ('<html>', status.Notice, '无法与 HTTPS 出口比较')):
            with self.subTest(seen=seen):
                client = mock.MagicMock()
                client.__enter__.return_value = client
                client.send.side_effect = lambda data: setattr(client, 'sent', data)
                client.recv.side_effect = lambda size: reply[:8] + client.sent[8:20] + reply[20:]
                fetch = mock.Mock(side_effect=seen) if isinstance(seen, Exception) else \
                    (lambda argv, timeout, seen=seen: seen)
                with mock.patch.object(socket, 'getaddrinfo', return_value=resolved), \
                        mock.patch.object(socket, 'socket', return_value=client), \
                        mock.patch.object(status, 'output', fetch):
                    result = status.udp_status('stun.example:3478', 2)
                self.assertIs(type(result), kind)
                self.assertIn('stun.example:3478 看到的出口 203.0.113.9', result)
                self.assertIn(said, result)
                client.connect.assert_called_once_with(('192.0.2.53', 3478))

    def test_udp_resolution_and_exchange_share_one_deadline(self):
        release = threading.Event()
        self.addCleanup(release.set)
        started = time.monotonic()
        with mock.patch.object(socket, 'getaddrinfo', side_effect=lambda *a: (release.wait(5), [])[1]):
            with self.assertRaisesRegex(socket.timeout, '解析 stun.example 超过 0.1 秒'):
                status.udp_status('stun.example:3478', 0.1)
        self.assertLess(time.monotonic() - started, 1.0)
        with mock.patch.object(socket, 'getaddrinfo', side_effect=socket.gaierror(-2, 'Name or service not known')):
            with self.assertRaisesRegex(OSError, '解析 stun.example 失败'):
                status.udp_status('stun.example:3478', 1)
        resolved = [(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP, '', ('192.0.2.53', 3478))]
        reply = stun(mapped('203.0.113.9'))
        timeouts = []
        client = mock.MagicMock()
        client.__enter__.return_value = client
        client.settimeout.side_effect = timeouts.append
        client.send.side_effect = lambda data: setattr(client, 'sent', data)
        client.recv.side_effect = lambda size: reply[:8] + client.sent[8:20] + reply[20:]
        ticks = iter([10.0, 11.4, 11.7])                # 1.4 s spent resolving, 0.3 s sending, out of 2.0 s
        with mock.patch.object(socket, 'getaddrinfo', return_value=resolved), \
                mock.patch.object(socket, 'socket', return_value=client), \
                mock.patch.object(status, 'output', return_value='203.0.113.9'):
            status.udp_status('stun.example:3478', 2.0, clock=lambda: next(ticks))
        self.assertEqual([round(value, 2) for value in timeouts], [0.6, 0.3])
        with mock.patch.object(socket, 'getaddrinfo', return_value=resolved), \
                mock.patch.object(socket, 'socket', return_value=client), \
                self.assertRaisesRegex(socket.timeout, '2 秒内没有完成'):
            status.udp_status('stun.example:3478', 2.0, clock=iter([10.0, 12.1]).__next__)

    def test_dns_reply_must_hold_what_it_counts(self):
        transaction, query = b'\x12\x34', b'\x12\x34' + bytes(10) + status.DNS_QUESTION
        whole = doh_answer(query).partition(b'\r\n\r\n')[2]
        self.assertEqual(status.dns_reply(whole, transaction, len(query)), 1)
        for reply in (whole[:12 + len(status.DNS_QUESTION)],            # counts one answer, holds none
                      doh_answer(query, answers=0).partition(b'\r\n\r\n')[2],
                      doh_answer(query, rcode=3).partition(b'\r\n\r\n')[2],
                      b'\x99\x99' + whole[2:], whole[:11]):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                status.dns_reply(reply, transaction, len(query))

    def test_doh_server_is_the_one_the_core_asks(self):
        self.assertEqual(status.doh_server(json.loads(TEMPLATE.read_text())), DOH)
        settings = {'dns': {'final': 'b', 'servers': [
            {'tag': 'a', 'type': 'https', 'server': '9.9.9.9'},
            {'tag': 'b', 'type': 'https', 'server': '1.0.0.1', 'tls': {'insecure': True}}]}}
        self.assertEqual(status.doh_server(settings), ('1.0.0.1', 443, '1.0.0.1', '/dns-query', False))
        del settings['dns']['final']
        del settings['dns']['servers'][1]['tag']            # None must not match an untagged second server
        self.assertEqual(status.doh_server(settings)[0], '9.9.9.9')
        for port in (0, None):
            with self.subTest(port=port):
                self.assertEqual(status.doh_server(
                    {'dns': {'servers': [{'type': 'https', 'server': '1.1.1.1', 'server_port': port}]}})[1], 443)
        for change in ({'server': 'dns.example'}, {'type': 'tls'}, {'server_port': 70000}, {'server_port': -1},
                       {'server_port': True}, {'server_port': False}, {'tls': {'server_name': 123}}, {'path': 123}):
            with self.subTest(change=change), self.assertRaises((ValueError, TypeError)):
                status.doh_server({'dns': {'servers': [{'type': 'https', 'server': '1.1.1.1', **change}]}})

    def test_unreadable_doh_server_is_a_greeting_only(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp, 'config.json')
            for text in ('{', '{"dns": {"servers": []}}', '{"dns": {"servers": [{"type": "udp"}]}}',
                         '{"dns": {"servers": [{"type": "https", "server": "1.1.1.1", "server_port": 70000}]}}',
                         '{"dns": {"servers": [{"type": "https", "server": "1.1.1.1", "tls": {"server_name": 1}}]}}'):
                with self.subTest(text=text):
                    config.write_text(text)
                    calls = []
                    with mock.patch.object(status, 'forwarding_status',
                                           lambda *args: calls.append(args) or '192.0.2.1:1080 接受无认证 SOCKS5'):
                        result = status.upstream_status(config, '192.0.2.1', '1080', 2)
                    self.assertIsInstance(result, status.Notice)
                    self.assertIn('只验证了握手', result)
                    self.assertEqual(calls, [('192.0.2.1', '1080', None, 2)])
            config.write_text(TEMPLATE.read_text())
            with mock.patch.object(status, 'forwarding_status', side_effect=status.StageError('tls', 'TLS 失败')):
                with self.assertRaisesRegex(status.StageError, 'TLS 失败（按磁盘上的配置探测'):
                    status.upstream_status(config, '192.0.2.1', '1080', 2, True)

    def test_custom_doh_and_dns_rules_report_tested_endpoint_and_downgrade_to_notice(self):
        with tempfile.TemporaryDirectory() as temp:
            config = Path(temp, 'config.json')
            for name, edit, want_stage, said in (
                    ('headers', lambda s: s['dns']['servers'][0].update(headers={'Authorization': 'Bearer x'}),
                     'tls', '未发 DoH 查询（无法复现配置中的 headers）'),
                    ('custom CA', lambda s: s['dns']['servers'][0]['tls'].update(certificate_path='/etc/ca.pem'),
                     'request', '未发 TLS 和 DoH 查询（无法复现配置中的 tls.certificate_path）'),
                    # The core's own trust store, which sing-box check accepts and its DoH uses as well.
                    ('global CA', lambda s: s.update(certificate={'certificate_path': ['/etc/ca.pem']}),
                     'request', '未发 TLS 和 DoH 查询（无法复现配置中的 certificate.certificate_path）'),
                    ('global store', lambda s: s.update(certificate={'store': 'mozilla'}),
                     'request', '未发 TLS 和 DoH 查询（无法复现配置中的 certificate.store=mozilla）'),
                    ('dns.rules', lambda s: s['dns'].update(rules=[{'domain': ['example.com'], 'server': 'other'}]),
                     'doh', '配置含 dns.rules，只测了默认端点 cloudflare-dns.com（1.1.1.1:443）')):
                with self.subTest(case=name):
                    settings = json.loads(TEMPLATE.read_text())
                    edit(settings)
                    config.write_text(json.dumps(settings))
                    stages = []
                    def fake_forward(upstream, port, doh, timeout, *, stage='doh'):
                        stages.append(stage)
                        return '192.0.2.1:1080 经 SOCKS5 到 cloudflare-dns.com（1.1.1.1:443）'
                    with mock.patch.object(status, 'forwarding_status', fake_forward):
                        result = status.upstream_status(config, '192.0.2.1', '1080', 2)
                    self.assertIsInstance(result, status.Notice)
                    self.assertEqual(stages, [want_stage])
                    self.assertIn('cloudflare-dns.com（1.1.1.1:443）', result)
                    self.assertIn(said, result)
            # What the core ignores, or does just as the probe does, is probed in full: sing-box 1.14.4
            # sends POST even with method GET, and its store "system" is the bundle the probe reads.
            for name, edit in (('method', lambda s: s['dns']['servers'][0].update(method='GET')),
                               ('system store', lambda s: s.update(certificate={'store': 'system'}))):
                with self.subTest(case=name):
                    settings = json.loads(TEMPLATE.read_text())
                    edit(settings)
                    config.write_text(json.dumps(settings))
                    with mock.patch.object(status, 'forwarding_status', return_value='probed') as forward:
                        result = status.upstream_status(config, '192.0.2.1', '1080', 2)
                    self.assertEqual((result, forward.call_args.kwargs), ('probed', {'stage': 'doh'}))
                    self.assertNotIsInstance(result, status.Notice)
            # With dns.rules, a default endpoint that fails after greeting is a Notice, while a dead SOCKS5 still fails.
            settings = json.loads(TEMPLATE.read_text())
            settings['dns']['rules'] = [{'domain': ['example.com'], 'server': 'other'}]
            config.write_text(json.dumps(settings))
            with mock.patch.object(status, 'forwarding_status', side_effect=status.StageError('doh', '403')):
                result = status.upstream_status(config, '192.0.2.1', '1080', 2)
            self.assertIsInstance(result, status.Notice)
            self.assertIn('默认端点 cloudflare-dns.com（1.1.1.1:443） 未通过', result)
            with mock.patch.object(status, 'forwarding_status', side_effect=status.StageError('connect', '连不上')):
                with self.assertRaises(status.StageError):
                    status.upstream_status(config, '192.0.2.1', '1080', 2)

    def test_tls_is_loaded_only_for_the_probe(self):
        # --local, the HEALTHCHECK and --fingerprint (also on the host's Python 3.6) do without it.
        tree = ast.parse(Path(status.__file__).read_text())
        top = {alias.name for node in tree.body if isinstance(node, ast.Import) for alias in node.names}
        self.assertNotIn('ssl', top)


class FakeTLS:
    """Stands in for the TLS session: answers the DoH request it is sent."""

    def __init__(self, raw, reply, requests):
        self.raw, self.reply, self.requests, self.pending = raw, reply, requests, b''

    def settimeout(self, value):
        pass

    def sendall(self, data):
        self.requests.append(data)
        self.pending = answer_post(data, self.reply)

    def recv(self, size):
        part, self.pending = self.pending[:size], self.pending[size:]
        return part

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.raw.close()


class Context:
    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.names, self.requests = reply, error, [], []
        self.check_hostname, self.verify_mode = True, ssl.CERT_REQUIRED

    def wrap_socket(self, raw, server_hostname):
        self.names.append(server_hostname)
        if self.error:
            raise self.error
        return FakeTLS(raw, self.reply, self.requests)


class Recorder:
    """A socket that notes every timeout set on it."""

    def __init__(self, sock, timeouts):
        self.sock, self.timeouts = sock, timeouts

    def settimeout(self, value):
        self.timeouts.append(value)
        self.sock.settimeout(value)

    def __getattr__(self, name):
        return getattr(self.sock, name)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.sock.close()


class Trickle(Recorder):
    """A socket that hands over at most one byte per read, as a peer that sends in pieces may."""

    def __init__(self, sock):
        super().__init__(sock, [])

    def recv(self, size):
        return self.sock.recv(min(size, 1))


class ForwardingTests(unittest.TestCase):
    """The probe of the upstream against a peer on a socketpair: nothing leaves this process."""

    def peer(self, script, tls=None, reply=doh_answer):
        """Answer each read of ours with the next scripted bytes, one byte per segment; then TLS, if given."""
        ours, theirs = socket.socketpair()
        self.addCleanup(theirs.close)

        def serve():
            for expected, answer in script:
                got = b''
                while len(got) < expected:
                    part = theirs.recv(expected - len(got))
                    if not part:
                        return
                    got += part
                if answer is None:
                    theirs.shutdown(socket.SHUT_WR)
                    return
                for byte in answer:          # the reader must loop
                    theirs.sendall(bytes([byte]))
            if tls:
                with tls.wrap_socket(theirs, server_side=True) as stream:
                    request = b''
                    while b'\r\n\r\n' not in request or len(parsed(request)[2]) < int(
                            parsed(request)[1].get('content-length', 0)):
                        part = stream.recv(4096)
                        if not part:
                            return
                        request += part
                    stream.sendall(answer_post(request, reply))

        def quietly():
            try:
                serve()
            except (OSError, ValueError):     # the probe gave up and closed its end first
                pass
        threading.Thread(target=quietly, daemon=True).start()
        return ours

    def run_probe(self, script, context, timeout=2, doh=DOH):
        with mock.patch.object(socket, 'create_connection', return_value=self.peer(script)), \
                mock.patch.object(ssl, 'create_default_context', return_value=context):
            return status.forwarding_status('192.168.5.34', '4066', doh, timeout)

    def stage(self, script, context=None, timeout=2):
        with self.assertRaises(status.StageError) as caught:
            self.run_probe(script, context or Context(doh_answer), timeout)
        return caught.exception.stage, str(caught.exception)

    def test_healthy_path_uses_the_configured_name(self):
        context = Context(doh_answer)
        result = self.run_probe([(3, b'\x05\x00'), (10, OK_CONNECT)], context)
        self.assertIn('192.168.5.34:4066 经 SOCKS5 到 cloudflare-dns.com（1.1.1.1:443），证书有效，DoH 有应答', result)
        self.assertEqual(context.names, ['cloudflare-dns.com'])
        with mock.patch.object(socket, 'create_connection', return_value=self.peer([(3, b'\x05\x00'), (10, OK_CONNECT)])), \
                mock.patch.object(ssl, 'create_default_context', return_value=context):
            tls_only = status.forwarding_status('192.168.5.34', '4066', DOH, 2, stage='tls')
        self.assertEqual(tls_only, '192.168.5.34:4066 经 SOCKS5 到 cloudflare-dns.com（1.1.1.1:443），证书有效')
        with mock.patch.object(socket, 'create_connection', return_value=self.peer([(3, b'\x05\x00'), (10, OK_CONNECT)])):
            req_only = status.forwarding_status('192.168.5.34', '4066', DOH, 2, stage='request')
        self.assertEqual(req_only, '192.168.5.34:4066 经 SOCKS5 连上 cloudflare-dns.com（1.1.1.1:443）')

    def test_doh_is_asked_as_the_core_asks(self):
        # sing-box 1.14.4 POSTs the query as the body (measured, also with method GET in its config).
        context = Context(doh_answer)
        self.assertIn('DoH 有应答', self.run_probe([(3, b'\x05\x00'), (10, OK_CONNECT)], context))
        (line, headers, body), = map(parsed, context.requests)
        self.assertEqual(line, 'POST /dns-query HTTP/1.0')
        self.assertEqual({name: headers[name] for name in ('host', 'content-type', 'accept', 'content-length')},
                         {'host': 'cloudflare-dns.com', 'content-type': 'application/dns-message',
                          'accept': 'application/dns-message', 'content-length': str(len(body))})
        self.assertEqual(body[2:], struct.pack('!5H', 0x0100, 1, 0, 0, 0) + status.DNS_QUESTION)
        # The upstream of these tests takes nothing else, as some do: a probe that asked with GET would fail.
        query = base64.urlsafe_b64encode(body).rstrip(b'=')
        self.assertIn(b' 405 ', answer_post(b'GET /dns-query?dns=' + query + b' HTTP/1.0\r\nHost: x\r\n\r\n'))

    def test_greeting_only(self):
        self.assertEqual(status.forwarding_status.__defaults__, (time.monotonic,))
        with mock.patch.object(socket, 'create_connection', return_value=self.peer([(3, b'\x05\x00')])):
            self.assertEqual(status.forwarding_status('192.0.2.1', '1080', None, 1), '192.0.2.1:1080 接受无认证 SOCKS5')
        for reply in (b'\x05\xff', b'HT', None):
            with self.subTest(reply=reply), \
                    mock.patch.object(socket, 'create_connection', return_value=self.peer([(3, reply)])), \
                    self.assertRaises(status.StageError) as caught:
                status.forwarding_status('192.0.2.1', '1080', None, 1)
            self.assertEqual(caught.exception.stage, 'greeting')

    def test_bound_address_of_every_type_is_accepted(self):
        for reply in BOUND:
            with self.subTest(reply=reply):
                self.assertIn('DoH 有应答', self.run_probe([(3, b'\x05\x00'), (10, reply)], Context(doh_answer)))

    def test_answers_that_come_a_byte_at_a_time_are_read_whole(self):
        ours = Trickle(self.peer([(3, b'\x05\x00'), (10, BOUND[1])]))
        with mock.patch.object(socket, 'create_connection', return_value=ours), \
                mock.patch.object(ssl, 'create_default_context', return_value=Context(doh_answer)):
            self.assertIn('DoH 有应答', status.forwarding_status('192.168.5.34', '4066', DOH, 2))
        with mock.patch.object(socket, 'create_connection', return_value=Trickle(self.peer([(3, b'\x05\x00')]))):
            self.assertEqual(status.forwarding_status('192.0.2.1', '1080', None, 1), '192.0.2.1:1080 接受无认证 SOCKS5')

    def test_each_stage_is_named(self):
        for script, want, said in (
                ([(3, b'\x05\xff')], 'greeting', '没有接受无认证 SOCKS5（应答 05ff）'),
                ([(3, None)], 'greeting', '应答 为空'),
                ([(3, b'\x05\x00'), (10, b'\x05\x04\x00\x01' + bytes(6))], 'request', '应答码 4：主机不可达），节点可能不可用'),
                ([(3, b'\x05\x00'), (10, b'\x05\x02\x00\x01' + bytes(6))], 'request', '规则不允许'),
                ([(3, b'\x05\x00'), (10, None)], 'request', '没有完整应答'),
                ([(3, b'\x05\x00'), (10, b'\x05\x00\x00\x01\x00\x00'), (0, None)], 'request', '没有完整应答'),
                ([(3, b'\x05\x00'), (10, b'\x05\x00\x00\x09' + bytes(6))], 'request', '地址类型 9'),
                ([(3, b'\x05\x00'), (10, b'\x04\x00\x00\x01' + bytes(6))], 'request', '格式不对'),
                ([(3, b'\x05\x00'), (10, b'\x05\x00\x01\x01' + bytes(6))], 'request', '格式不对')):
            with self.subTest(script=script):
                stage, text = self.stage(script)
                self.assertEqual(stage, want)
                self.assertIn(said, text)

    def test_dead_node_shows_at_tls_and_is_not_called_a_certificate_problem(self):
        stage, said = self.stage([(3, b'\x05\x00'), (10, OK_CONNECT)],
                                 Context(error=ssl.SSLEOFError(8, 'EOF occurred in violation of protocol')))
        self.assertEqual(stage, 'tls')
        self.assertIn('节点不可用', said)
        stage, said = self.stage([(3, b'\x05\x00'), (10, OK_CONNECT)],
                                 Context(error=ssl.SSLCertVerificationError(1, 'certificate verify failed')))
        self.assertEqual(stage, 'tls')
        self.assertIn('证书校验失败', said)

    def test_doh_answer_must_answer_this_query(self):
        for reply in (doh_answer(bytes(12) + status.DNS_QUESTION),                     # another transaction
                      lambda q: doh_answer(q, rcode=2),                                 # SERVFAIL
                      lambda q: doh_answer(q, answers=0),
                      lambda q: doh_answer(q, records=0),                               # counted, not there
                      lambda q: doh_answer(q, status_line=b'403 Forbidden'),
                      lambda q: doh_answer(q).replace(b'\r\n\r\n', b'\r\n'),
                      b''):
            with self.subTest(reply=reply):
                self.assertEqual(self.stage([(3, b'\x05\x00'), (10, OK_CONNECT)], Context(reply))[0], 'doh')

    def test_one_deadline_for_everything(self):
        ticks = itertools.count(0, 0.7)            # each look at the clock costs 0.7 s
        with self.assertRaises(status.StageError) as caught, \
                mock.patch.object(socket, 'create_connection',
                                  return_value=self.peer([(3, b'\x05\x00'), (10, OK_CONNECT)])), \
                mock.patch.object(ssl, 'create_default_context', return_value=Context(doh_answer)):
            status.forwarding_status('192.168.5.34', '4066', DOH, 2, clock=lambda: next(ticks))
        self.assertIn('2 秒内没有完成', str(caught.exception))

    def test_every_wait_is_bounded_by_what_is_left(self):
        timeouts = []
        ours = Recorder(self.peer([(3, b'\x05\x00'), (10, OK_CONNECT)]), timeouts)
        clock = itertools.count(0, 0.01)
        with mock.patch.object(socket, 'create_connection', return_value=ours) as connect, \
                mock.patch.object(ssl, 'create_default_context', return_value=Context(doh_answer)):
            status.forwarding_status('192.168.5.34', '4066', DOH, 5, clock=lambda: next(clock))
        self.assertLessEqual(connect.call_args.kwargs['timeout'], 4)
        self.assertTrue(timeouts and all(0 < value <= 5 for value in timeouts), timeouts)
        self.assertEqual(timeouts, sorted(timeouts, reverse=True))

    def test_unreachable_upstream_is_the_connect_stage(self):
        with mock.patch.object(socket, 'create_connection', side_effect=ConnectionRefusedError(111, 'Connection refused')):
            with self.assertRaises(status.StageError) as caught:
                status.forwarding_status('192.168.5.34', '4067', DOH, 2)
        self.assertEqual(caught.exception.stage, 'connect')
        self.assertIn('连不上 192.168.5.34:4067', str(caught.exception))


@unittest.skipUnless(shutil.which('openssl'), 'openssl makes the certificate')
class RealTLSTests(ForwardingTests.__base__):
    """A real TLS handshake through the probe, with a certificate made for the test only."""

    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.cert, key = Path(cls.temp.name, 'cert.pem'), Path(cls.temp.name, 'key.pem')
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1',
                        '-nodes', '-keyout', str(key), '-out', str(cls.cert), '-days', '2', '-subj', '/CN=doh.test',
                        '-addext', 'subjectAltName=DNS:doh.test'], check=True, capture_output=True)
        cls.server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        cls.server.load_cert_chain(str(cls.cert), str(key))

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    peer = ForwardingTests.peer

    def probe(self, name, verify=True, bundle=None, bound=OK_CONNECT):
        ours = self.peer([(3, b'\x05\x00'), (10, bound)], tls=self.server)
        with mock.patch.object(socket, 'create_connection', return_value=ours), \
                mock.patch.object(status, 'CA_BUNDLE', bundle or self.cert):
            return status.forwarding_status('192.0.2.1', '1080', ('1.1.1.1', 443, name, '/dns-query', verify), 5)

    def test_certificate_from_the_bundle_and_the_configured_name(self):
        self.assertIn('doh.test（1.1.1.1:443），证书有效，DoH 有应答', self.probe('doh.test'))

    def test_wrong_name_or_unknown_issuer_is_a_certificate_problem(self):
        for name, bundle in (('other.test', None), ('doh.test', Path(self.temp.name, 'none.pem'))):
            with self.subTest(name=name, bundle=bundle):
                with self.assertRaises(status.StageError) as caught:
                    self.probe(name, bundle=bundle)
                self.assertEqual(caught.exception.stage, 'tls')
                self.assertIn('证书校验失败', str(caught.exception))

    def test_bound_address_of_every_type_is_read_whole(self):
        # A byte of it left unread would come before the server's first TLS record and break the handshake.
        for bound in BOUND:
            with self.subTest(bound=bound):
                self.assertIn('DoH 有应答', self.probe('doh.test', bound=bound))

    def test_insecure_configuration_is_not_checked_either(self):
        self.assertIn('证书没有校验（配置里是 tls.insecure）', self.probe('other.test', verify=False))


if __name__ == '__main__':
    unittest.main()
