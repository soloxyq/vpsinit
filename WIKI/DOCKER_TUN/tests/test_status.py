"""Offline tests of docker-tun-status. No commands or network; the live host is never read."""

import contextlib
import hashlib
import io
import json
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import status


TUN = 'sing-tun0'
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
        self.servers = ['8.8.8.8']
        self.files = 'all owned by root'
        self.network = []
        for target, name, value in (
                (status, 'output', self.output), (status, 'LOADED', self.loaded), (status, 'CORE', self.core),
                (status, 'SOCKETS', (self.tcp, self.tcp6)),
                (status, 'IF_INET6', self.if_inet6), (status, 'nameservers', lambda: self.servers),
                (status, 'dns_answer', self.probe('dns')), (status, 'https_status', self.probe('https')),
                (status, 'socks_status', self.probe('socks')), (status, 'udp_status', self.probe('udp')),
                (status, 'files_status', self.owners),
                (status.shutil, 'which', lambda tool: tool)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def probe(self, name):
        def record(*args):
            self.network.append(name)
            return name
        return record

    def owners(self):
        if isinstance(self.files, Exception):
            raise self.files
        return self.files

    def output(self, argv, timeout):
        if argv[:3] == ['ip', '-j', '-4']:
            if argv[3] == 'addr':
                return json.dumps([self.link])
            device, table = self.routes[argv[5]]
            return json.dumps([{'dev': device, **({'table': table} if table else {})}])
        self.assertEqual(argv[:2], [sys.executable, '-I'])
        name, *args = Path(argv[2]).name, *argv[3:]
        if name == 'config.py':
            return f'{TUN} 172.31.255.1/30 192.168.5.34 4066'
        if args == ['direct-cidrs']:
            return '192.168.0.0/16 10.0.0.0/8'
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
        self.assertEqual(self.network, ['socks', 'dns', 'https'])
        self.assertNotIn('[FAIL]', text)
        self.assertNotIn('[WARN]', text)

    def test_local_sends_nothing(self):
        code, text = self.run_main('--local', '--udp')
        self.assertEqual((code, self.network), (0, []), text)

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
        code, text = self.run_main('--local')
        self.assertEqual(code, 0)
        self.assertIn('[WARN] 核心配置', text)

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

    def test_public_probe_is_not_the_upstream_itself(self):
        self.routes.update({'8.8.8.8': ('eth0', None), '1.1.1.1': (TUN, '2022')})
        self.servers = ['1.1.1.1']
        with mock.patch.object(status, 'read_settings', return_value=(TUN, '172.31.255.1/30', '8.8.8.8', '1080')), \
                mock.patch.object(status, 'policy_status', return_value='intact'):
            code, text = self.run_main('--local')
        self.assertEqual(code, 0, text)
        self.assertIn('公网路由：1.1.1.1 dev', text)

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
    def test_both_socket_tables_are_read(self):
        # sshd may listen on an IPv6 socket only ("ListenAddress ::"), which /proc/net/tcp does not list.
        self.assertEqual(status.SOCKETS, (Path('/proc/net/tcp'), Path('/proc/net/tcp6')))

    def test_files_that_only_root_may_write(self):
        for uid, gid, mode, exposed in ((0, 0, 0o644, False), (0, 0, 0o755, False), (0, 0, 0o664, False),
                                        (0, 1007, 0o644, False), (0, 1007, 0o664, True), (1007, 0, 0o644, True),
                                        (0, 0, 0o646, True), (1007, 1007, 0o600, True)):
            with self.subTest(uid=uid, gid=gid, mode=oct(mode)):
                info = types.SimpleNamespace(st_uid=uid, st_gid=gid, st_mode=0o100000 | mode)
                self.assertEqual(status.exposed(info), exposed)

    def test_every_file_that_root_runs_is_looked_at(self):
        root = types.SimpleNamespace(st_uid=0, st_gid=0, st_mode=0o100755)
        other = types.SimpleNamespace(st_uid=1007, st_gid=1007, st_mode=0o100755)
        link = types.SimpleNamespace(st_uid=0, st_gid=0, st_mode=0o120777)
        paths = [*status.INSTALLED.values(), status.CORE, status.LIBDIR, Path('/etc/sing-box')]
        self.assertEqual(status.files_status.__code__.co_names.count('lstat'), 1)
        for loose in (None, *paths):
            for kind, info, said in (('owner', other, '可以改写'), ('link', link, '符号链接')):
                with self.subTest(loose=loose, kind=kind), \
                        mock.patch.object(Path, 'lstat', lambda path: info if path == loose else root):
                    if loose is None:
                        self.assertEqual(status.files_status(), f'{len(paths)} 项只有 root 能改写')
                    else:
                        with self.assertRaisesRegex(RuntimeError, f'{said}.*{loose}$'):
                            status.files_status()

    def test_timeout_is_an_ordinary_failure(self):
        with mock.patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('ip', 3)):
            with self.assertRaises(RuntimeError):
                status.output(['ip'], 3)

    def test_socks_greeting(self):
        for reply, accepted in ((b'\5\0', True), (b'\5\xff', False), (b'HT', False), (b'', False)):
            with self.subTest(reply=reply):
                ours, theirs = socket.socketpair()
                theirs.sendall(reply)
                theirs.shutdown(socket.SHUT_WR)
                with theirs, mock.patch.object(socket, 'create_connection', return_value=ours):
                    if accepted:
                        status.socks_status('192.0.2.1', '1080', 1)
                        self.assertEqual(theirs.recv(8), b'\5\1\0')
                    else:
                        with self.assertRaises(RuntimeError):
                            status.socks_status('192.0.2.1', '1080', 1)

    def test_socks_greeting_split_across_reads(self):
        ours = mock.MagicMock()
        ours.__enter__.return_value = ours
        ours.recv.side_effect = [b'\5', b'\0']
        with mock.patch.object(socket, 'create_connection', return_value=ours):
            status.socks_status('192.0.2.1', '1080', 1)
        self.assertEqual([call.args for call in ours.recv.call_args_list], [(2,), (1,)])


if __name__ == '__main__':
    unittest.main()
