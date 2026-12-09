#!/usr/bin/python3 -I
"""host-accept.py's judgement, offline.

    python3 -I -B tests/test_host_accept.py

host-accept.py is loaded from its path (its name has a hyphen) without running main(). Its
command runner and every socket function are replaced, so no command runs and nothing reaches
the network: each test feeds a check what ip, ping, a socket or a web site would have answered
and looks at the PASS / FAIL / UNVERIFIED lines it yields. The route samples are real output of
the host this was written on.
"""
import sys
sys.dont_write_bytecode = True

import errno
import importlib.util
import io
import ipaddress
import json
import re
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import types
import unittest
from unittest import mock
import urllib.error

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location('host_accept', HERE / 'host-accept.py')
ha = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ha)
# The real functions, before any test replaces them on the module.
REAL_RUN, REAL_FETCH, REAL_SUMS = ha.run, ha.fetch, ha.SUMS

IP = ha.IP
GATEWAY, DEV = '172.24.32.1', 'eth0'
CORE_UID = 999
DEFAULT_ROUTE = json.dumps([{'dst': 'default', 'gateway': GATEWAY, 'dev': DEV, 'protocol': '2',
                             'flags': ['onlink']}])
VIA_TUN = '[{"dst":"1.1.1.1","dev":"xq-tun","table":"20260","prefsrc":"172.30.255.1","flags":[],"uid":65534,"cache":[]}]'
VIA_ETH = '[{"dst":"172.24.32.1","dev":"eth0","prefsrc":"172.24.41.203","flags":[],"uid":999,"cache":[]}]'
EXIT = '198.51.100.7'          # RFC 5737 documentation addresses for what the sites answer
OTHER = '203.0.113.9'


def get(dst, uid, family=4, proto=None, dport=None):
    """The command line route_get() runs, as FakeRun's key."""
    how = f' ipproto {proto} dport {dport}' if proto else ''
    return f'{IP} -N -j -{family} route get {dst}{how} uid {uid}'


class FakeRun:
    """Answers commands from a table {command line: (returncode, stdout, stderr)}."""

    def __init__(self, table):
        self.table, self.calls = table, []

    def __call__(self, args, timeout=10):
        key = ' '.join(args)
        self.calls.append(key)
        if key not in self.table:
            raise AssertionError(f'unexpected command: {key}')
        answer = self.table[key]
        if isinstance(answer, list):        # one answer per call, in order
            answer = answer.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        code, out, err = answer
        return subprocess.CompletedProcess(args, code, out, err)


def ok(out):
    return 0, out, ''


def on_routes(**override):
    table = {
        f'{IP} -N -j -4 route show table main default': ok(DEFAULT_ROUTE),
        get('1.1.1.1', 65534): ok(VIA_TUN),
        get(GATEWAY, 65534): ok(VIA_ETH),
        get(GATEWAY, 65534, proto='udp', dport=53): ok(VIA_TUN),
        get(GATEWAY, 65534, proto='tcp', dport=53): ok(VIA_TUN),
        get(GATEWAY, CORE_UID, proto='tcp', dport=4066): ok(VIA_ETH),
    }
    table.update(override)
    return table


def dns_reply(qid, addresses, rcode=0, cname=False):
    question = ha.dns_query('example.com', qid)[12:]
    answers = b''
    if cname:
        answers += b'\xc0\x0c' + struct.pack('!HHIH', 5, 1, 60, 2) + b'\xc0\x0c'
    for address in addresses:
        answers += b'\xc0\x0c' + struct.pack('!HHIH', 1, 1, 60, 4) + socket.inet_aton(address)
    header = struct.pack('!6H', qid, 0x8180 | rcode, 1, len(addresses) + cname, 0, 0)
    return header + question + answers


def answering(addresses, **how):
    """A stand-in for udp_exchange/tcp_dns that answers the query it is given."""
    return lambda addr, payload, timeout: dns_reply(struct.unpack('!H', payload[:2])[0], addresses, **how)


def stun_reply(txid, address, xor=True):
    value = int(ipaddress.IPv4Address(address))
    attr = struct.pack('!HHBBHI', 0x0020 if xor else 0x0001, 8, 0, 1,
                       40000 ^ (0x2112 if xor else 0), value ^ (ha.STUN_COOKIE if xor else 0))
    software = struct.pack('!HH', 0x8022, 3) + b'abc\0'      # padded to 4 bytes
    body = software + attr
    return struct.pack('!HHI12s', 0x0101, len(body), ha.STUN_COOKIE, txid) + body


class Base(unittest.TestCase):
    def setUp(self):
        # Nothing may reach the system unless a test puts a stand-in in place.
        def refuse(*args, **kwargs):
            raise AssertionError('a test reached the real system')
        for name in ('run', 'resolve', 'udp_exchange', 'tcp_dns', 'tcp_connect', 'tcp_bound_probe',
                     'udp_bound_send', 'fetch'):
            patcher = mock.patch.object(ha, name, side_effect=refuse)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(ha.pwd, 'getpwnam', return_value=types.SimpleNamespace(pw_uid=CORE_UID))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ctx = ha.Ctx(1.0, 'https://www.google.com/generate_204', 'https://icanhazip.com')

    def fake_run(self, table):
        fake = FakeRun(table)
        patcher = mock.patch.object(ha, 'run', fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def statuses(self, fn):
        out = []
        code = ha.run_checks((('label', fn),), self.ctx, out=out.append)
        return [line.split(':', 1)[0] for line in out[:-1]], out, code


class RouteTest(Base):
    def test_real_samples(self):
        self.fake_run(on_routes())
        status, _, detail = ha.route_line('x', '1.1.1.1', 65534, 'xq-tun', '20260')
        self.assertEqual((status, detail), ('PASS', 'dev xq-tun table 20260'))
        status, _, detail = ha.route_line('x', GATEWAY, 65534, DEV, 'main')
        self.assertEqual((status, detail), ('PASS', 'dev eth0 table main'))

    def test_wrong_path_fails(self):
        self.fake_run(on_routes(**{get('1.1.1.1', 65534): ok(VIA_ETH)}))
        status, _, detail = ha.route_line('x', '1.1.1.1', 65534, 'xq-tun', '20260')
        self.assertEqual(status, 'FAIL')
        self.assertIn('dev eth0 table main', detail)

    def test_numeric_main_table_and_types(self):
        self.assertEqual(ha.describe_route({'dev': 'eth0', 'table': '254'}), 'dev eth0 table main')
        self.assertEqual(ha.describe_route({'dev': 'lo', 'table': '255', 'type': '2'}), 'dev lo table 255 type 2')
        self.fake_run({get('1.1.1.1', 65534): ok('[{"dev":"xq-tun","table":"20260","type":"6"}]')})
        self.assertEqual(ha.route_line('x', '1.1.1.1', 65534, 'xq-tun', '20260')[0], 'FAIL')

    def test_kernel_error_fails_and_garbage_is_unverified(self):
        self.fake_run({get('1.1.1.1', 65534): (2, '', 'RTNETLINK answers: Invalid argument\n')})
        status, _, detail = ha.route_line('x', '1.1.1.1', 65534, 'xq-tun', '20260')
        self.assertEqual(status, 'FAIL')
        self.assertIn('Invalid argument', detail)
        self.fake_run({get('1.1.1.1', 65534): ok('not json')})
        with self.assertRaises(ha.Unverified):
            ha.route_get('1.1.1.1', 65534)

    def test_kernel_path_all_pass(self):
        fake = self.fake_run(on_routes())
        statuses, out, code = self.statuses(ha.check_kernel_path)
        self.assertEqual(statuses, ['PASS'] * 5, out)
        self.assertEqual(code, 0)
        self.assertIn(get(GATEWAY, CORE_UID, proto='tcp', dport=4066), fake.calls)

    def test_kernel_path_private_route_through_tun_fails(self):
        self.fake_run(on_routes(**{get(GATEWAY, 65534): ok(VIA_TUN)}))
        statuses, out, code = self.statuses(ha.check_kernel_path)
        self.assertEqual(statuses, ['PASS', 'FAIL', 'PASS', 'PASS', 'PASS'], out)
        self.assertEqual(code, 1)

    def test_kernel_path_dns_direct_fails(self):
        self.fake_run(on_routes(**{get(GATEWAY, 65534, proto='udp', dport=53): ok(VIA_ETH)}))
        self.assertEqual(self.statuses(ha.check_kernel_path)[0], ['PASS', 'PASS', 'FAIL', 'PASS', 'PASS'])

    def test_kernel_path_without_core_account(self):
        self.fake_run(on_routes())
        with mock.patch.object(ha.pwd, 'getpwnam', side_effect=KeyError('xq-proxy')):
            statuses, out, code = self.statuses(ha.check_kernel_path)
        self.assertEqual(statuses, ['PASS'] * 4 + ['UNVERIFIED'], out)
        self.assertEqual(code, 2)

    def test_public_gateway_is_not_judged(self):
        self.ctx._gateway = ('198.51.100.1', DEV)
        self.fake_run({get('1.1.1.1', 65534): ok(VIA_TUN),
                       get('198.51.100.1', 65534, proto='udp', dport=53): ok(VIA_TUN),
                       get('198.51.100.1', 65534, proto='tcp', dport=53): ok(VIA_TUN),
                       get('198.51.100.1', CORE_UID, proto='tcp', dport=4066): ok(VIA_ETH)})
        self.assertEqual(self.statuses(ha.check_kernel_path)[0][1], 'UNVERIFIED')

    def test_missing_ip_or_gateway_is_unverified(self):
        self.fake_run({f'{IP} -N -j -4 route show table main default': FileNotFoundError(IP)})
        statuses, out, code = self.statuses(ha.check_kernel_path)
        self.assertEqual((statuses, code), (['UNVERIFIED'], 2))
        self.assertIn('找不到 /usr/sbin/ip', out[0])
        self.ctx = ha.Ctx()
        self.fake_run({f'{IP} -N -j -4 route show table main default': ok('[]')})
        self.assertEqual(self.statuses(ha.check_kernel_path)[0], ['UNVERIFIED'])
        # A default route via xq-tun is ignored, and the lowest metric wins.
        self.ctx = ha.Ctx()
        self.fake_run({f'{IP} -N -j -4 route show table main default': ok(json.dumps([
            {'dst': 'default', 'gateway': '172.30.255.2', 'dev': 'xq-tun', 'metric': 0},
            {'dst': 'default', 'gateway': '172.24.32.254', 'dev': 'eth1', 'metric': 200},
            {'dst': 'default', 'gateway': GATEWAY, 'dev': DEV, 'metric': 100},
        ]))})
        self.assertEqual(self.ctx.gateway(), (GATEWAY, DEV))


class IPv6Test(Base):
    def test_unreachable_passes(self):
        self.fake_run({get(ha.PUBLIC_V6, 65534, family=6): (2, '', 'RTNETLINK answers: No route to host\n')})
        ha.tcp_connect.side_effect = None
        ha.tcp_connect.return_value = (None, OSError(errno.ENETUNREACH, 'Network is unreachable'), None)
        self.assertEqual(self.statuses(ha.check_ipv6)[0], ['PASS', 'PASS'])

    def test_routable_and_connected_or_timeout_fails(self):
        self.fake_run({get(ha.PUBLIC_V6, 65534, family=6): ok('[{"dst":"2606:4700:4700::1111","dev":"eth0"}]')})
        ha.tcp_connect.side_effect = None
        ha.tcp_connect.return_value = (None, None, '2001:db8::2')
        self.assertEqual(self.statuses(ha.check_ipv6)[0], ['FAIL', 'FAIL'])
        # A local/broadcast route type or a TCP timeout is not a local block.
        self.fake_run({get(ha.PUBLIC_V6, 65534, family=6): ok('[{"dst":"2606:4700:4700::1111","dev":"lo","type":"2"}]')})
        ha.tcp_connect.return_value = (None, socket.timeout('timed out'), None)
        self.assertEqual(self.statuses(ha.check_ipv6)[0], ['FAIL', 'FAIL'])
        # Unreachable route type (7) passes.
        self.fake_run({get(ha.PUBLIC_V6, 65534, family=6): ok('[{"dst":"2606:4700:4700::1111","dev":"lo","type":"7"}]')})
        ha.tcp_connect.return_value = (None, OSError(errno.EHOSTUNREACH, 'No route to host'), None)
        self.assertEqual(self.statuses(ha.check_ipv6)[0], ['PASS', 'PASS'])

    def test_no_ipv6_socket_passes(self):
        self.fake_run({get(ha.PUBLIC_V6, 65534, family=6): (2, '', 'RTNETLINK answers: Network is unreachable')})
        ha.tcp_connect.side_effect = OSError(errno.EAFNOSUPPORT, 'Address family not supported')
        self.assertEqual(self.statuses(ha.check_ipv6)[0], ['PASS', 'PASS'])

    def test_ipv6_permission_or_tool_errors_are_unverified_and_keep_tcp_probe(self):
        for bad_err in ('RTNETLINK answers: Permission denied\n',
                        'RTNETLINK answers: Operation not permitted\n',
                        'RTNETLINK answers: Invalid argument\n',
                        'Cannot open netlink socket: Operation not permitted\n',
                        ''):
            with self.subTest(bad_err=bad_err):
                self.fake_run({get(ha.PUBLIC_V6, 65534, family=6): (2, '', bad_err)})
                ha.tcp_connect.side_effect = None
                ha.tcp_connect.return_value = (None, None, '2001:db8::2')
                statuses, out, code = self.statuses(ha.check_ipv6)
                self.assertEqual((statuses, code), (['UNVERIFIED', 'FAIL'], 1), out)
        # Even if ip times out or returns unparseable JSON, check_ipv6 yields UNVERIFIED for route and still runs TCP probe.
        self.fake_run({get(ha.PUBLIC_V6, 65534, family=6): subprocess.TimeoutExpired([IP], 10)})
        ha.tcp_connect.side_effect = None
        ha.tcp_connect.return_value = (None, OSError(errno.ENETUNREACH, 'Network is unreachable'), None)
        self.assertEqual(self.statuses(ha.check_ipv6)[0], ['UNVERIFIED', 'PASS'])


class BootUnitTest(Base):
    def boot_cmd(self):
        return (f'{ha.SYSTEMCTL} show xq-proxy-boot.service '
                '--property=LoadState,UnitFileState,FragmentPath,DropInPaths,NeedDaemonReload')

    def boot_out(self, **overrides):
        base = {'LoadState': 'loaded', 'UnitFileState': 'enabled',
                'FragmentPath': '/etc/systemd/system/xq-proxy-boot.service',
                'DropInPaths': '', 'NeedDaemonReload': 'no'}
        base.update(overrides)
        return ''.join(f'{k}={v}\n' for k, v in base.items())

    def test_boot_unit_enabled_disabled_and_unverified(self):
        self.fake_run({self.boot_cmd(): ok(self.boot_out())})
        self.assertEqual(self.statuses(ha.check_boot_unit)[0], ['PASS'])
        for bad in ({'UnitFileState': 'disabled'}, {'LoadState': 'not-found'},
                    {'FragmentPath': '/run/systemd/system/xq-proxy-boot.service'},
                    {'DropInPaths': '/etc/systemd/system/xq-proxy-boot.service.d/x.conf'},
                    {'NeedDaemonReload': 'yes'}):
            self.fake_run({self.boot_cmd(): ok(self.boot_out(**bad))})
            self.assertEqual(self.statuses(ha.check_boot_unit)[0], ['FAIL'], bad)
        self.fake_run({self.boot_cmd(): (1, '', 'Failed to connect to bus: Host is down\n')})
        self.assertEqual(self.statuses(ha.check_boot_unit)[0], ['UNVERIFIED'])


class ResolverAndDnsTest(Base):
    def test_resolver(self):
        ha.resolve.side_effect = None
        ha.resolve.return_value = [(2, 1, 6, '', ('93.184.215.14', 443))] * 2
        statuses, out, _ = self.statuses(ha.check_resolver)
        self.assertEqual(statuses, ['PASS'])
        self.assertTrue(out[0].endswith('— 93.184.215.14'), out)
        ha.resolve.side_effect = socket.gaierror(-3, 'Temporary failure in name resolution')
        self.assertEqual(self.statuses(ha.check_resolver)[0], ['FAIL'])
        ha.resolve.side_effect = TimeoutError('超过 1 秒没有结果')
        self.assertEqual(self.statuses(ha.check_resolver)[0], ['FAIL'])

    def test_takeover_answers_pass(self):
        ha.udp_exchange.side_effect = answering(['93.184.215.14'])
        ha.tcp_dns.side_effect = answering(['93.184.215.14'], cname=True)
        statuses, out, code = self.statuses(ha.check_dns_takeover)
        self.assertEqual((statuses, code), (['PASS', 'PASS'], 0), out)
        self.assertEqual(ha.udp_exchange.call_args[0][0], ('8.8.8.8', 53))

    def test_rejected_or_bad_answers_fail(self):
        ha.udp_exchange.side_effect = ConnectionRefusedError(errno.ECONNREFUSED, 'Connection refused')
        ha.tcp_dns.side_effect = answering(['93.184.215.14'], rcode=2)
        statuses, out, _ = self.statuses(ha.check_dns_takeover)
        self.assertEqual(statuses, ['FAIL', 'FAIL'])
        self.assertIn('ECONNREFUSED', out[0])
        self.assertIn('RCODE 2', out[1])
        ha.udp_exchange.side_effect = socket.timeout('timed out')
        self.assertEqual(self.statuses(ha.check_dns_takeover)[0], ['FAIL', 'FAIL'])

    def test_answer_parser(self):
        self.assertEqual(ha.dns_answer_ipv4(dns_reply(7, ['192.0.2.1', '192.0.2.2'], cname=True), 7),
                         ['192.0.2.1', '192.0.2.2'])
        for packet, qid in ((dns_reply(7, ['192.0.2.1']), 8),          # someone else's reply
                            (dns_reply(7, ['192.0.2.1'])[:-2], 7),     # truncated
                            (dns_reply(7, [], cname=True), 7),         # no A record
                            (ha.dns_query('example.com', 7), 7),       # the query itself
                            (b'\0' * 5, 7)):
            with self.assertRaises(ValueError):
                ha.dns_answer_ipv4(packet, qid)


LOCAL = '172.24.41.203'                 # eth0's address on the host the samples come from
NEIGH = f'{IP} -N -j -4 neigh show to 1.1.1.1 dev {DEV} nud all'
FAILED = '[{"dst":"1.1.1.1","state":["FAILED"]}]'          # what ARP leaves when nobody answers
INCOMPLETE = '[{"dst":"1.1.1.1","state":["INCOMPLETE"]}]'  # ... while it is still asking
REJECTED = [(3, 13, LOCAL)]           # the guard's reject: 3/13 sent by this host
ARP_FAILED = [(3, 1, LOCAL)]          # the kernel's own host unreachable after failed ARP
EHOSTUNREACH = OSError(errno.EHOSTUNREACH, 'No route to host')
# struct sock_extended_err + sender of the guard's 3/13, as recvmsg(MSG_ERRQUEUE) gave it on that host.
RECVERR_SAMPLE = bytes.fromhex('7100000002030d00000000000000000002000000ac1829cb0000000000000000')


class AntiLeakTest(Base):
    def setUp(self):
        super().setUp()
        self.ctx._gateway = (GATEWAY, DEV)
        ha.tcp_bound_probe.side_effect = None
        ha.udp_bound_send.side_effect = None
        ha.udp_bound_send.return_value = ('SO_BINDTODEVICE', OSError(errno.EPERM, 'Operation not permitted'), LOCAL)

    def tcp(self, error, icmp=(), took=0.0, before='[]', after='[]', method='SO_BINDTODEVICE', local=LOCAL):
        """The TCP line for a probe that ended so, with dev's neighbour table as read before and after."""
        answer = lambda value: ok(value) if isinstance(value, str) else value
        self.fake = self.fake_run({NEIGH: [answer(before), answer(after)]})
        ha.tcp_bound_probe.return_value = (method, error, local, list(icmp), took)
        statuses, out, _ = self.statuses(ha.check_anti_leak)
        return statuses[0], out[0]

    def test_guard_reject_passes(self):
        status, line = self.tcp(EHOSTUNREACH, REJECTED)
        self.assertEqual(status, 'PASS', line)
        self.assertIn('（0.0s）；本机拒绝（ICMP 3/13 来自 172.24.41.203），eth0 上没有 1.1.1.1 的邻居条目', line)
        self.assertEqual(self.fake.calls, [NEIGH, NEIGH])
        self.assertEqual(ha.tcp_bound_probe.call_args[0], (('1.1.1.1', 443), DEV, self.ctx.timeout))

    def test_time_never_decides(self):
        # The guard's reject after a SYN retransmission (a blocking connect takes ~1 s) or a slow
        # machine still passes, and says nothing about ARP.
        for took in (1.02, 3.1):
            status, line = self.tcp(EHOSTUNREACH, REJECTED, took=took)
            self.assertEqual(status, 'PASS', line)
            self.assertNotIn('ARP', line)

    def test_arp_failure_after_three_seconds_fails(self):
        # The guard gone: the SYN goes to ARP for the on-link public address, which fails ~3 s later.
        status, line = self.tcp(EHOSTUNREACH, ARP_FAILED, took=3.06, after=FAILED)
        self.assertEqual(status, 'FAIL', line)
        self.assertIn('（3.1s，约 3 秒，像 ARP 无人应答）', line)
        self.assertIn('eth0 上新出现 1.1.1.1 的邻居条目（FAILED）', line)

    def test_three_seconds_alone_is_unverified(self):
        for icmp in (ARP_FAILED, []):
            status, line = self.tcp(EHOSTUNREACH, icmp, took=3.06)
            self.assertEqual(status, 'UNVERIFIED', line)
            self.assertIn('像 ARP 无人应答', line)

    def test_entry_already_there_is_unverified(self):
        status, line = self.tcp(EHOSTUNREACH, REJECTED, before=FAILED, after=FAILED)
        self.assertEqual(status, 'UNVERIFIED', line)
        self.assertIn('eth0 上原有 1.1.1.1 的邻居条目（FAILED）', line)
        self.assertIn('重启 WSL', line)

    def test_unreadable_neighbour_table_is_unverified(self):
        refused = (1, '', 'Cannot send dump request: Operation not permitted\n')
        for before, after in ((refused, '[]'), ('[]', refused), ('[]', 'not json'), (FileNotFoundError(IP), '[]')):
            status, line = self.tcp(EHOSTUNREACH, REJECTED, before=before, after=after)
            self.assertEqual(status, 'UNVERIFIED', (before, after, line))
            self.assertIn('读不到 eth0 的邻居表', line)

    def test_icmp_from_another_host_fails(self):
        # The bound route through the gateway (blackhole gone) and no guard: a router answers at once.
        for icmp in ([(3, 13, GATEWAY)], [(3, 1, '198.51.100.1')]):
            status, line = self.tcp(EHOSTUNREACH, icmp)
            self.assertEqual(status, 'FAIL', line)
            self.assertIn(f'来自 {icmp[0][2]}（不是本机）：SYN 已离开本机', line)

    def test_timeout(self):
        status, line = self.tcp(socket.timeout('timed out'), took=8.0, after=INCOMPLETE)
        self.assertEqual(status, 'FAIL', line)
        self.assertIn('连接超时（8.0s）；eth0 上新出现 1.1.1.1 的邻居条目（INCOMPLETE）', line)
        status, line = self.tcp(socket.timeout('timed out'), took=8.0)
        self.assertEqual(status, 'UNVERIFIED', line)
        self.assertIn('无法判断', line)

    def test_errors_without_the_guards_answer_are_unverified(self):
        for error in (EHOSTUNREACH, ConnectionRefusedError(errno.ECONNREFUSED, 'Connection refused'),
                      OSError(errno.ENETUNREACH, 'x'), OSError(errno.EINVAL, 'x')):
            status, line = self.tcp(error)          # nothing in the error queue (a kernel that queues none)
            self.assertEqual(status, 'UNVERIFIED', (error, line))
        self.assertIn('错误队列为空', line)
        # EPERM or EACCES with an ICMP error queued as well is not a plain local drop either.
        self.assertEqual(self.tcp(PermissionError(errno.EPERM, 'x'), ARP_FAILED)[0], 'UNVERIFIED')
        # A local 3/13 that is not EHOSTUNREACH, or one beside another error, is no proof either.
        self.assertEqual(self.tcp(EHOSTUNREACH, REJECTED + ARP_FAILED)[0], 'UNVERIFIED')
        # Without the socket's own address no sender can be told apart: neither PASS nor FAIL.
        self.assertEqual(self.tcp(EHOSTUNREACH, REJECTED, local=None)[0], 'UNVERIFIED')

    def test_a_local_drop_passes_only_with_a_clean_neighbour_table(self):
        # EPERM/EACCES fail the connect itself (a local drop, a prohibit route): ARP never gives them.
        for error in (PermissionError(errno.EPERM, 'Operation not permitted'),
                      PermissionError(errno.EACCES, 'Permission denied')):
            status, line = self.tcp(error)
            self.assertEqual(status, 'PASS', line)
            self.assertIn(f'本机规则同步拒绝了发送（{errno.errorcode[error.errno]}', line)
            self.assertIn('eth0 上没有 1.1.1.1 的邻居条目', line)
            self.assertEqual(self.tcp(error, before=FAILED, after=FAILED)[0], 'UNVERIFIED')
            self.assertEqual(self.tcp(error, after=INCOMPLETE)[0], 'FAIL')

    def test_connected_or_unicast_if(self):
        self.assertEqual(self.tcp(None, local=LOCAL)[0], 'FAIL')
        self.assertEqual(self.tcp(None, method='IP_UNICAST_IF', local=LOCAL)[0], 'FAIL')
        self.assertEqual(self.tcp(None, method='IP_UNICAST_IF', local=ha.TUN_IP)[0], 'UNVERIFIED')
        # TCP takes its way out from SO_BINDTODEVICE alone: under IP_UNICAST_IF nothing went to eth0.
        status, line = self.tcp(EHOSTUNREACH, [(3, 13, ha.TUN_IP)], method='IP_UNICAST_IF', local=ha.TUN_IP)
        self.assertEqual(status, 'UNVERIFIED', line)
        self.assertIn('内核不按 IP_UNICAST_IF 为 TCP 选出口', line)

    def test_udp_classification(self):
        self.fake_run({NEIGH: [ok('[]'), ok('[]')]})
        ha.tcp_bound_probe.return_value = ('SO_BINDTODEVICE', EHOSTUNREACH, LOCAL, REJECTED, 0.0)
        for udp_result, expected in ((('SO_BINDTODEVICE', OSError(errno.EPERM, 'x'), LOCAL), 'PASS'),
                                     (('SO_BINDTODEVICE', None, LOCAL), 'FAIL'),
                                     (('IP_UNICAST_IF', None, ha.TUN_IP), 'UNVERIFIED'),
                                     (('SO_BINDTODEVICE', OSError(errno.EINVAL, 'x'), LOCAL), 'UNVERIFIED')):
            self.fake_run({NEIGH: [ok('[]'), ok('[]')]})
            ha.udp_bound_send.return_value = udp_result
            self.assertEqual(self.statuses(ha.check_anti_leak)[0], ['PASS', expected], udp_result)

    def test_no_bind_method_is_unverified(self):
        self.fake_run({NEIGH: [ok('[]'), ok('[]')]})
        ha.tcp_bound_probe.side_effect = ha.Unverified('SO_BINDTODEVICE 和 IP_UNICAST_IF 都不可用')
        self.assertEqual(self.statuses(ha.check_anti_leak)[0], ['UNVERIFIED'])

    def test_neighbour_command(self):
        self.fake_run({NEIGH: ok(FAILED)})
        self.assertEqual(ha.neighbours('1.1.1.1', DEV), [{'dst': '1.1.1.1', 'state': ['FAILED']}])


class ErrorQueueSocket:
    """A socket whose error queue holds the given (level, type, data) ancillary items, one per read."""

    def __init__(self, *items):
        self.items, self.calls = list(items), []

    def setblocking(self, flag):
        self.calls.append(('setblocking', flag))

    def recvmsg(self, size, ancsize, flags):
        self.calls.append(('recvmsg', flags))
        if not self.items:
            raise BlockingIOError(errno.EAGAIN, 'Resource temporarily unavailable')
        return b'', [self.items.pop(0)], 0, ('1.1.1.1', 443)


class ErrorQueueTest(unittest.TestCase):
    def test_reads_every_icmp_error_without_waiting(self):
        local = bytearray(RECVERR_SAMPLE)
        local[4] = 1                                    # SO_EE_ORIGIN_LOCAL: not an ICMP error
        s = ErrorQueueSocket((socket.IPPROTO_IP, ha.IP_RECVERR, RECVERR_SAMPLE),
                             (socket.IPPROTO_IP, ha.IP_RECVERR, bytes(local)),
                             (socket.IPPROTO_IP, ha.IP_RECVERR, RECVERR_SAMPLE[:20]))
        self.assertEqual(ha.icmp_errors(s), [(3, 13, LOCAL)])
        # Non-blocking first: a socket with a timeout would wait it out on the empty queue.
        self.assertEqual(s.calls[0], ('setblocking', False))
        self.assertEqual({c[1] for c in s.calls[1:]}, {socket.MSG_ERRQUEUE})

    def test_bound_probe_asks_for_errors(self):
        class Probe(FakeSocket):
            def setsockopt(self, level, name, value):
                self.options.append((level, name, value))
                FakeSocket.last = self

            def getsockname(self):
                return (LOCAL, 40000)

            setblocking = ErrorQueueSocket.setblocking
            recvmsg = ErrorQueueSocket.recvmsg

            def __init__(self, *args):
                super().__init__(*args)
                self.items, self.calls = [(socket.IPPROTO_IP, ha.IP_RECVERR, RECVERR_SAMPLE)], []

        with mock.patch.object(ha.socket, 'socket', Probe):
            method, error, local, icmp, took = ha.tcp_bound_probe(('1.1.1.1', 443), 'eth0', 1.0)
        self.assertEqual((method, error.errno, local, icmp), ('SO_BINDTODEVICE', errno.EHOSTUNREACH, LOCAL, REJECTED))
        self.assertIn((socket.IPPROTO_IP, ha.IP_RECVERR, 1), FakeSocket.last.options)
        self.assertGreaterEqual(took, 0)


class FakeSocket:
    """Enough of a socket for tcp_connect(): SO_BINDTODEVICE refused, the rest recorded."""
    refuse_unicast = False

    def __init__(self, *args):
        self.options = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def setsockopt(self, level, name, value):
        if name == ha.SO_BINDTODEVICE or self.refuse_unicast:
            raise PermissionError(errno.EPERM, 'Operation not permitted')
        self.options.append((level, name, value))
        FakeSocket.last = self

    def settimeout(self, timeout):
        pass

    def connect(self, addr):
        raise OSError(errno.EHOSTUNREACH, 'No route to host')


class BindFallbackTest(unittest.TestCase):
    def test_unicast_if_gets_the_index_in_network_order(self):
        with mock.patch.object(ha.socket, 'socket', FakeSocket), \
                mock.patch.object(ha.socket, 'if_nametoindex', return_value=2):
            method, error, local = ha.tcp_connect(socket.AF_INET, ('1.1.1.1', 443), 1.0, dev='eth0')
        self.assertEqual((method, local), ('IP_UNICAST_IF', None))
        self.assertEqual(error.errno, errno.EHOSTUNREACH)
        self.assertEqual(FakeSocket.last.options, [(socket.IPPROTO_IP, ha.IP_UNICAST_IF, b'\0\0\0\2')])

    def test_neither_method(self):
        with mock.patch.object(ha.socket, 'socket', FakeSocket), \
                mock.patch.object(FakeSocket, 'refuse_unicast', True), \
                mock.patch.object(ha.socket, 'if_nametoindex', return_value=2):
            with self.assertRaises(ha.Unverified):
                ha.tcp_connect(socket.AF_INET, ('1.1.1.1', 443), 1.0, dev='eth0')


def ping_output(dst, replies, sent, extra=''):
    lines = [f'PING {dst} ({dst}) 56(84) bytes of data.']
    lines += [f'64 bytes from {dst}: icmp_seq={i + 1} ttl=64 time=0.5 ms' for i in range(replies)]
    lines += [extra] if extra else []
    lines += ['', f'--- {dst} ping statistics ---',
              f'{sent} packets transmitted, {replies} received, {100 - 100 * replies // sent}% packet loss']
    return '\n'.join(lines) + '\n'


class PingTest(Base):
    def setUp(self):
        super().setUp()
        self.ctx._gateway = (GATEWAY, DEV)

    def ping(self, dst, count, answer):
        self.fake_run({f'{ha.PING} -n -c {count} -W 2 {dst}': answer})

    def test_public_icmp(self):
        self.ping(ha.TEST_NET, 2, ok(ping_output(ha.TEST_NET, 2, 2)))
        statuses, out, _ = self.statuses(ha.check_icmp_public)
        self.assertEqual(statuses, ['FAIL'])
        self.assertIn('gVisor', out[0])
        self.ping(ha.TEST_NET, 2, (1, ping_output(ha.TEST_NET, 0, 2), ''))
        self.assertEqual(self.statuses(ha.check_icmp_public)[0], ['PASS'])
        self.ping(ha.TEST_NET, 2, (2, '', 'ping: sendmsg: Operation not permitted\n'))
        self.assertEqual(self.statuses(ha.check_icmp_public)[0], ['PASS'])
        self.ping(ha.TEST_NET, 2, (2, '', 'ping: socket: Operation not permitted\n'))
        self.assertEqual(self.statuses(ha.check_icmp_public)[0], ['UNVERIFIED'])
        self.ping(ha.TEST_NET, 2, FileNotFoundError(ha.PING))
        self.assertEqual(self.statuses(ha.check_icmp_public)[0], ['UNVERIFIED'])

    def test_private_ping(self):
        self.ping(GATEWAY, 1, ok(ping_output(GATEWAY, 1, 1)))
        self.assertEqual(self.statuses(ha.check_private_ping)[0], ['PASS'])
        filtered = 'From 172.24.41.203 icmp_seq=1 Packet filtered'
        self.ping(GATEWAY, 1, (1, ping_output(GATEWAY, 0, 1, filtered), ''))
        statuses, out, _ = self.statuses(ha.check_private_ping)
        self.assertEqual(statuses, ['FAIL'])
        self.assertIn('Packet filtered', out[0])
        self.ping(GATEWAY, 1, (1, ping_output(GATEWAY, 0, 1), ''))
        self.assertEqual(self.statuses(ha.check_private_ping)[0], ['UNVERIFIED'])

    def test_public_gateway_private_ping_unverified(self):
        self.ctx._gateway = ('198.51.100.1', DEV)
        self.assertEqual(self.statuses(ha.check_private_ping)[0], ['UNVERIFIED'])


class HttpsAndUdpTest(Base):
    def sites(self, answers):
        def fetch(url, timeout):
            answer = answers[url]
            if isinstance(answer, BaseException):
                raise answer
            return answer
        ha.fetch.side_effect = fetch

    def test_https_and_exit(self):
        self.sites({self.ctx.https_url: (204, b''), ha.EXIT_URL: (200, f'{EXIT}\n'.encode())})
        self.assertEqual(self.statuses(ha.check_https)[0], ['PASS', 'PASS'])
        self.assertEqual(self.ctx.exit_ip, EXIT)

    def test_https_failures(self):
        self.ctx.exit_ip = None
        self.sites({self.ctx.https_url: urllib.error.HTTPError(self.ctx.https_url, 403, 'x', {}, None),
                    ha.EXIT_URL: (200, b'2001:db8::1\n')})
        statuses, out, _ = self.statuses(ha.check_https)
        self.assertEqual(statuses, ['FAIL', 'UNVERIFIED'])
        self.assertIn('HTTP 403', out[0])
        self.assertIsNone(self.ctx.exit_ip)
        self.sites({self.ctx.https_url: urllib.error.URLError(ConnectionResetError(errno.ECONNRESET, 'reset')),
                    ha.EXIT_URL: urllib.error.URLError(socket.timeout('timed out'))})
        self.assertEqual(self.statuses(ha.check_https)[0], ['FAIL', 'UNVERIFIED'])

    def test_fetch_ignores_proxy_variables(self):
        with mock.patch.dict(ha.os.environ, {'https_proxy': 'http://192.0.2.1:9'}), \
                mock.patch.object(ha.urllib.request, 'build_opener') as build:
            build.return_value.open.return_value.__enter__.return_value = types.SimpleNamespace(
                status=204, read=lambda size: b'')
            self.assertEqual(REAL_FETCH('https://example.invalid/', 1.0), (204, b''))
        handler = build.call_args[0][0]
        self.assertIsInstance(handler, ha.urllib.request.ProxyHandler)
        self.assertEqual(handler.proxies, {})

    def test_stun_parser_and_query(self):
        txid = b'\1' * 12
        self.assertEqual(ha.stun_mapped_ipv4(stun_reply(txid, EXIT), txid), EXIT)
        self.assertEqual(ha.stun_mapped_ipv4(stun_reply(txid, EXIT, xor=False), txid), EXIT)
        for packet in (stun_reply(b'\2' * 12, EXIT), stun_reply(txid, EXIT)[:24], b''):
            with self.assertRaises(ValueError):
                ha.stun_mapped_ipv4(packet, txid)
        ha.resolve.side_effect = None
        ha.resolve.return_value = [(2, 2, 17, '', ('192.0.2.53', 3478))]
        ha.udp_exchange.side_effect = lambda addr, request, timeout: stun_reply(request[8:20], OTHER)
        self.assertEqual(ha.stun_query('stun.cloudflare.com', 3478, 1.0), OTHER)
        request = ha.udp_exchange.call_args[0][1]
        self.assertEqual(struct.unpack('!HHI', request[:8]), (1, 0, ha.STUN_COOKIE))

    def udp(self, results):
        def query(host, port, timeout):
            answer = results[host]
            if isinstance(answer, BaseException):
                raise answer
            return answer
        return mock.patch.object(ha, 'stun_query', side_effect=query)

    def test_udp_classification(self):
        self.ctx.exit_ip = EXIT
        with self.udp({'stun.cloudflare.com': EXIT}):
            self.assertEqual(self.statuses(ha.check_udp)[0], ['PASS'])
        with self.udp({'stun.cloudflare.com': OTHER}):
            self.assertEqual(self.statuses(ha.check_udp)[0], ['FAIL'])
        with self.udp({'stun.cloudflare.com': socket.timeout('timed out'), 'stun.l.google.com': EXIT}):
            statuses, out, _ = self.statuses(ha.check_udp)
            self.assertEqual(statuses, ['PASS'])
            self.assertIn('stun.l.google.com:19302', out[0])
        with self.udp({'stun.cloudflare.com': socket.timeout('timed out'),
                       'stun.l.google.com': ValueError('不是这次 Binding 请求的成功应答')}):
            self.assertEqual(self.statuses(ha.check_udp)[0], ['UNVERIFIED'])
        self.ctx.exit_ip = None
        with self.udp({'stun.cloudflare.com': EXIT}):
            self.assertEqual(self.statuses(ha.check_udp)[0], ['UNVERIFIED'])



class FingerprintTest(Base):
    def setUp(self):
        super().setUp()
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: [p.unlink() for p in self.dir.iterdir()] and self.dir.rmdir())
        self.files = []
        for name in ('xq-proxyctl', 'xq-proxy.service', 'xq-proxy-boot.service', 'proxy.bash'):
            (self.dir / name).write_bytes(name.encode())
            self.files.append((self.dir / name, name))
        self.digest = {name: ha.hashlib.sha256(name.encode()).hexdigest() for _, name in self.files}
        for target, value in (('SUMS', self.dir / 'SHA256SUMS'), ('deployed_files', lambda: self.files)):
            patcher = mock.patch.object(ha, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def sums(self, entries):
        (self.dir / 'SHA256SUMS').write_text(''.join(f'{d}  scripts/xq-proxy/{n}\n' for n, d in entries.items()))

    def test_all_match(self):
        self.sums(self.digest)
        statuses, out, code = self.statuses(ha.check_fingerprint)
        self.assertEqual((statuses, code), (['PASS'] * 4, 0))
        self.assertIn(self.digest['xq-proxyctl'][:12], out[0])

    def test_mismatch_missing_and_unlisted(self):
        entries = dict(self.digest, **{'xq-proxy.service': '0' * 64})
        del entries['proxy.bash']
        self.sums(entries)
        (self.dir / 'xq-proxy-boot.service').unlink()
        statuses, out, code = self.statuses(ha.check_fingerprint)
        self.assertEqual(statuses, ['PASS', 'FAIL', 'FAIL', 'UNVERIFIED'], out)
        self.assertIn('000000000000', out[1])
        self.assertIn('文件不存在', out[2])
        self.assertEqual(code, 1)

    def test_no_sums_file(self):
        self.assertEqual(self.statuses(ha.check_fingerprint)[0], ['UNVERIFIED'])

    def test_load_sums(self):
        path = self.dir / 'SHA256SUMS'
        path.write_text(f'{"a" * 64}  scripts/xq-proxy/xq-proxyctl\r\n{"b" * 64} *README.md\nnot a line\n')
        self.assertEqual(ha.load_sums(path), {'scripts/xq-proxy/xq-proxyctl': 'a' * 64, 'README.md': 'b' * 64})

    def test_repository_sums_located(self):
        # Reading the repository's own file: it lists every deployed file by the name looked up.
        self.assertEqual(REAL_SUMS, HERE.parents[2] / 'SHA256SUMS')
        sums = ha.load_sums(REAL_SUMS)
        for name in ('xq-proxyctl', 'xq-proxy.service', 'xq-proxy-boot.service', 'proxy.bash'):
            self.assertRegex(sums[f'scripts/xq-proxy/{name}'], '^[0-9a-f]{64}$')


class OffTest(Base):
    def table(self, rules4='[]', routes4='[]', links='[{"ifname":"lo"},{"ifname":"eth0"}]', route=None):
        return {
            f'{IP} -N -j link show': ok(links),
            f'{IP} -N -j -4 rule show': ok(rules4),
            f'{IP} -N -j -6 rule show': ok('[{"priority":0,"table":"255"},{"priority":32766,"table":"254"}]'),
            f'{IP} -N -j -4 route show table all': ok(routes4),
            f'{IP} -N -j -6 route show table all': ok('[{"dst":"fe80::/64","dev":"eth0","table":"254"}]'),
            f'{IP} -N -j -4 route show table main default': ok(DEFAULT_ROUTE),
            get('1.1.1.1', 65534): ok(route or '[{"dst":"1.1.1.1","gateway":"172.24.32.1","dev":"eth0","flags":[]}]'),
        }

    def test_clean_off(self):
        self.fake_run(self.table())
        self.assertEqual(self.statuses(ha.check_off_residue)[0], ['PASS'] * 5)
        self.assertEqual(self.statuses(ha.check_off_route)[0], ['PASS'])

    def test_residue(self):
        self.fake_run(self.table(rules4='[{"priority":18402,"iif":"lo","table":"20260"}]',
                                 routes4='[{"type":"6","dst":"default","table":"20260","metric":32760}]',
                                 links='[{"ifname":"xq-tun"}]', route=VIA_TUN))
        statuses, out, _ = self.statuses(ha.check_off_residue)
        self.assertEqual(statuses, ['FAIL', 'FAIL', 'PASS', 'FAIL', 'PASS'], out)
        self.assertIn('18402', out[1])
        self.assertEqual(self.statuses(ha.check_off_route)[0], ['FAIL'])

    def test_unlistable_is_unverified_and_foreign_v6_priorities_allowed(self):
        table = self.table()
        table[f'{IP} -N -j -6 rule show'] = (255, '', 'RTNETLINK answers: Address family not supported\n')
        self.fake_run(table)
        self.assertEqual(self.statuses(ha.check_off_residue)[0], ['PASS', 'PASS', 'UNVERIFIED', 'PASS', 'PASS'])
        # IPv6 only reserves 18388-18392 and 18402; 18400/18401/18395 on IPv6 are not ours.
        table = self.table()
        table[f'{IP} -N -j -6 rule show'] = ok('[{"priority":18395,"table":"254"},{"priority":18400,"table":"254"}]')
        self.fake_run(table)
        self.assertEqual(self.statuses(ha.check_off_residue)[0], ['PASS'] * 5)

    def test_direct_https(self):
        ha.fetch.side_effect = None
        ha.fetch.return_value = (200, f'{EXIT}\n'.encode())
        statuses, out, _ = self.statuses(ha.check_off_direct)
        self.assertEqual(statuses, ['PASS'])
        self.assertIn(EXIT, out[0])
        ha.fetch.side_effect = urllib.error.URLError(socket.gaierror(-3, 'Temporary failure'))
        self.assertEqual(self.statuses(ha.check_off_direct)[0], ['FAIL'])


class RunnerTest(Base):
    def lines(self, *lines):
        return lambda ctx: iter(lines)

    def test_exit_codes_and_format(self):
        for lines, code in (((('PASS', 'a', 'x'),), 0),
                            ((('PASS', 'a', 'x'), ('UNVERIFIED', 'b', 'y')), 2),
                            ((('UNVERIFIED', 'b', 'y'), ('FAIL', 'c', 'z')), 1)):
            out = []
            self.assertEqual(ha.run_checks((('l', self.lines(*lines)),), self.ctx, out=out.append), code)
            for line in out[:-1]:
                self.assertRegex(line, r'^(PASS|FAIL|UNVERIFIED): \S.* — \S')
            self.assertIn(f'退出码 {code}', out[-1])

    def test_errors_inside_a_check_are_unverified(self):
        def broken(ctx):
            yield 'PASS', 'first', 'ok'
            raise KeyError('surprise')

        def refused(ctx):
            raise ha.Unverified('找不到 /usr/bin/ping')
            yield

        out = []
        code = ha.run_checks((('坏', broken), ('拒', refused)), self.ctx, out=out.append)
        self.assertEqual(code, 2)
        self.assertEqual(out[1], "UNVERIFIED: 坏 — 检查本身出错：KeyError: 'surprise'")
        self.assertEqual(out[2], 'UNVERIFIED: 拒 — 找不到 /usr/bin/ping')
        self.assertIn('PASS 1，FAIL 0，UNVERIFIED 2', out[3])

    def test_main_picks_checks_by_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / 'enabled'
            for exists, expected in ((False, ha.OFF_CHECKS), (True, ha.ON_CHECKS)):
                if exists:
                    marker.write_text('1\n')
                with mock.patch.object(ha, 'RUNTIME', marker), \
                        mock.patch.object(ha, 'run_checks', return_value=2) as runner, \
                        mock.patch('sys.stdout', io.StringIO()):
                    self.assertEqual(ha.main([]), 2)
                self.assertIs(runner.call_args[0][0], expected)
            with mock.patch.object(ha, 'run_checks', return_value=0) as runner, \
                    mock.patch('sys.stdout', io.StringIO()):
                ha.main(['--expect', 'off', '--timeout', '3'])
            self.assertIs(runner.call_args[0][0], ha.OFF_CHECKS)
            self.assertEqual(runner.call_args[0][1].timeout, 3.0)

    def test_a_usage_error_has_its_own_exit_status(self):
        # 2 is "no FAIL, some UNVERIFIED": a wrong option must not read as an acceptance result.
        for argv in (['--expect', 'maybe'], ['--timeout', 'x'], ['--unknown']):
            with mock.patch.object(ha, 'run_checks') as runner, mock.patch('sys.stderr', io.StringIO()) as err, \
                    self.assertRaises(SystemExit) as caught:
                ha.main(argv)
            self.assertEqual(caught.exception.code, 3, argv)
            self.assertIn('usage:', err.getvalue())
            runner.assert_not_called()

    def test_command_runner_environment(self):
        with mock.patch.object(ha.subprocess, 'run', return_value='done') as run:
            self.assertEqual(REAL_RUN([IP, 'rule', 'show'], 7), 'done')
        kwargs = run.call_args[1]
        self.assertEqual((kwargs['env'], kwargs['cwd'], kwargs['timeout']), (ha.ENV, '/', 7))
        self.assertTrue(kwargs['close_fds'])

    def test_command_timeout_is_unverified(self):
        self.fake_run({f'{IP} rule show': subprocess.TimeoutExpired([IP], 10)})
        with self.assertRaises(ha.Unverified):
            ha.command([IP, 'rule', 'show'])

    def test_checks_are_read_only(self):
        # No check may run anything that writes: only ip queries, systemctl show and ping, by absolute path.
        source = (HERE / 'host-accept.py').read_text(encoding='utf-8')
        for word in ('sudo', "'add'", "'del'", "'delete'", "'flush'", "'change'", 'nft', 'sysctl',
                     'write_text', 'write_bytes', 'unlink', 'mkdir'):
            self.assertFalse(word in source, word)
        self.assertNotRegex(source, r'(?<![.\w])open\(')     # opener.open() is the HTTP request
        self.assertEqual(set(re.findall(r"command\(\[(\w+)", source)), {'PING', 'SYSTEMCTL'})
        self.assertEqual(re.findall(r"command\(\[SYSTEMCTL,\s*'(\w+)'", source), ['show'])
        self.assertEqual(set(re.findall(r"\[(IP), '-N', '-j'", source)), {'IP'})



if __name__ == '__main__':
    unittest.main(verbosity=1)
