#!/usr/bin/env python3
"""Offline controller regressions: temporary files, fake kernel, no network/root.

The fake kernel answers only the exact commands the controller is expected to
issue, by their absolute paths, and runs no process. Sockets (but for their address
conversions), subprocesses and syslog are replaced too, so no test reaches the
network, the journal or the host configuration. The SOCKS5 handshake probe, which
the controller hands to runuser as Python source, is run in this process against a
simulated Karing port. The tests of what an interpreter imports run /usr/bin/python3
itself, and the one of an ordinary account's invocation runs the controller as the
non-root user running the tests; neither gets past what it shows.
"""
import ast
import base64
import builtins
import contextlib
import copy
import errno
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import syslog
import tempfile
import time
import traceback
from types import SimpleNamespace
import unittest
from unittest import mock

CONTROLLER = Path(__file__).with_name('xq-proxyctl')
if len(sys.argv) > 1 and not sys.argv[1].startswith('-'):
    CONTROLLER = Path(sys.argv.pop(1))

DNS_MARK = 0x02000000
DELETE_TABLE = 'delete table inet xq_proxy\n'
CONNTRACK_DELETE = ('-D', '-f', 'ipv4', '--zone', '20262', '--mark', '0x2000000/0x2000000')
CONNTRACK_MAPPINGS = ('-L', '-f', 'ipv4', '--zone', '20262', '--mark', '0x2000000/0x2000000')
ZONE_ENTRY = ('udp      17 25 src=127.0.0.1 dst=10.255.255.254 sport=40000 dport=53 src=127.0.0.1 '
              'dst=127.0.0.1 sport=40 dport=40000 mark={mark} zone=20262 use=1')
# What conntrack-tools 1.4.6 prints when its delete reaches an entry that has gone since its dump.
DELETE_STOPPED = "conntrack v1.4.6 (conntrack-tools): Operation failed: such conntrack doesn't exist"
# Routes of table 20260 as ip -j prints them (names, not ip -N numbers).
TUN_ROUTE = {'dst': 'default', 'dev': 'xq-tun', 'scope': 'link', 'flags': []}
BLACKHOLE_ROUTE = {'type': 'blackhole', 'dst': 'default', 'metric': 32760, 'flags': []}
UNREACHABLE_ROUTE = {'type': 'unreachable', 'dst': 'default', 'dev': 'lo', 'metric': 1024, 'flags': [], 'pref': 'medium'}
ROUTE_NUMBERS = {'blackhole': '6', 'unreachable': '7'}
TUN_READY = ([('172.30.255.1', 30)], True)
START_LIMIT_HIT = ('Job for xq-proxy.service failed because start of the service was attempted too often.\n'
                   'See "systemctl status xq-proxy.service" and "journalctl -xeu xq-proxy.service" for details.\n'
                   'To force a start use "systemctl reset-failed xq-proxy.service"\n'
                   'followed by "systemctl start xq-proxy.service" again.')
PROBE_OK = (True, '成功（默认 DNS 10.255.255.254，example.com A）')
DNS_TAKEOVER = 'DNS 接管：应用 IPv4 TCP/UDP 53 → 127.0.0.1:40 → 代理 DoH；WSL 继续管理 resolver'
CHECK_OK = '配置检查：DNS 入口、接管规则、路由和运行版本正常'
NOT_PROBED = '默认 DNS 连通性：未探测（先修复配置异常）'
NEED_CONNTRACK = '需要安装 conntrack，才能精确清理本功能的 DNS 映射；未改变网络'
UNCHANGED = '；未改变网络'
KARING_FAILED = 'Karing 172.21.32.1:4066 SOCKS5 握手失败：'
REFUSED = 'ConnectionRefusedError: [Errno 111] Connection refused'
OFF_HINT = '未自动回退直连。恢复原网络请执行 sudo xq-proxyctl off。'
BAD_BASELINE = '原 DNS 备份无效，且无法核实 WSL 原 DNS；保留保护规则，拒绝误恢复 TUN DNS'
# Read-only probes by which ON decides whether it starts from a clean OFF (conntrack,
# when it is installed, is also asked for leftover DNS mappings).
RESIDUE_PROBES = [('systemctl','is-active','--quiet','xq-proxy.service'), ('nft','list','table','inet','xq_proxy'),
                  ('ip','-N','-j','-4','rule','show'), ('ip','-N','-j','-4','route','show','table','all'),
                  ('ip','-N','-j','-6','rule','show'), ('ip','-N','-j','-6','route','show','table','all')]
PENDING = '开启尚未完成（上一次 xq_proxyon 中断、失败或被拒绝）：'
BLOCKING = '防直连规则停在只阻断形态：新 DNS 被拒绝，不是直连；其余流量只能经 TUN 走代理，否则被拒绝'
GUARD_LOST_HINT = ('防直连规则表缺失：DNS 和绑定物理网卡的程序可能正在直连。'
                   '请执行 sudo xq-proxyctl on 重建，或执行 sudo xq-proxyctl off 恢复原网络。')
BLOCKING_WAYS = '。处理好这一项之后请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭'
STALE_GUARD = ('已加载的防直连规则不是本版本控制器生成的规则（升级后尚未重新加载）；'
               '防直连仍然有效，请执行 xq_proxyon 重新加载')
CORE_MARK = 0x04000000
CT_CONFLICT = ('其他 nft 表使用 conntrack mark/zone，无法确认 DNS zone 20262、标记 0x02000000 和核心连接标记 '
               '0x04000000 无冲突；拒绝覆盖')
# The one listing of the entry port: TCP and UDP, the socket's uid and inode (-e), no processes.
SS_ENTRY = ('ss','-H','-l','-n','-e','-t','-u','sport','=',':40')
# The same with the processes (-p), which only the controller before 2026-11-27 asked for: the fake
# kernel answers it as ss does, so that a test can show what that controller made of it.
SS_WITH_PROCESSES = ('ss','-H','-l','-n','-e','-p','-t','-u','sport','=',':40')
# As ss prints it for root: the socket's uid (left out for uid 0), inode, and what follows (its
# cgroup among it, a path its owner names); the process holding it is in the fake /proc.
FOREIGN_LISTENER = ('udp   UNCONN 0      0      127.0.0.1:40 0.0.0.0:* '
                    'ino:52011 sk:3005 cgroup:/system.slice/dnsmasq.service <->')
FOREIGN_HOLDER = (777, 'dnsmasq')
PORT_TAKEN = 'DNS 端口 40 已被其他进程占用，拒绝启用：udp 127.0.0.1:40 由 dnsmasq（pid 777）以 uid 0 监听'
ENTRY_TAKEN = 'DNS 入口端口 40 上有不属于代理核心的监听：'
FOREIGN_MARK_RULE = {'rule': {'family': 'ip', 'table': 'mangle', 'chain': 'output',
                              'expr': [{'match': {'op': '==', 'left': {'ct': {'key': 'mark'}}, 'right': 1}},
                                       {'accept': None}]}}
TUN_ROUTE_REPLACE = ('ip','-4','route','replace','default','dev','xq-tun','table','20260')
BLACKHOLE_REPLACE = ('ip','-4','route','replace','blackhole','default','metric','32760','table','20260')
TUN_QUERY = ('ip','-j','-4','address','show','dev','xq-tun')
RESTART = ('systemctl','restart','xq-proxy.service')
RESET_FAILED = ('systemctl','reset-failed','xq-proxy.service')
# Where the controller must find its tools: the fake kernel records each call by the
# tool's short name, and fails any command given by a bare name (found through PATH).
TOOLS = {'/usr/sbin/ip': 'ip', '/usr/sbin/nft': 'nft', '/usr/bin/ss': 'ss',
         '/usr/bin/systemctl': 'systemctl', '/usr/sbin/runuser': 'runuser'}
UNIT_CAPS = ('systemctl','show','--property=AmbientCapabilities','--property=CapabilityBoundingSet',
             'xq-proxy.service')
# What systemctl show prints for the unit of this version (lower case, its own order).
CORE_CAPS = 'cap_net_bind_service cap_net_admin cap_net_raw'
# The entry of every controller before the one that records it.
LEGACY_ENTRY = ZONE_ENTRY.replace('sport=40 ', 'sport=1053 ')
THRESHOLD_FAULT = ('net.ipv4.ip_unprivileged_port_start 为 {}：普通用户可以绑定 DNS 入口 127.0.0.1:40，'
                   '无法保证入口只属于代理核心；请把它恢复为大于 40 的值（内核默认 1024）')
UNIT_FAULT = ('xq-proxy.service 的 {} 没有 CAP_NET_BIND_SERVICE：代理核心无法监听 DNS 入口 127.0.0.1:40。'
              '请安装本版本的服务单元并执行 systemctl daemon-reload')
FOURTH_ONLY = ('默认 resolver 缺少 IPv4 DNS：glibc 只使用前 3 个 nameserver，它们都是被阻断的 IPv6，'
               '后面的 IPv4 不会被查询')
GLIBC_DEFAULT_NOTE = 'glibc 在 {} 中没有找到可用的 nameserver，使用默认的 127.0.0.1；它的查询同样被接管'
MOVE_PENDING = ('DNS 入口已改为 127.0.0.1:40，记录中的 DNS 映射仍可能指向旧入口 127.0.0.1:1053'
                '（任何用户都能监听的端口）；请执行 xq_proxyon 迁移')
MOVE_EVENT = ('DNS entry moves from 127.0.0.1:1053 to 127.0.0.1:40: block-only guard loaded, '
              'mappings to the old entry are deleted')
NOT_COMPLETE = PENDING + '代理核心没有启动完成，或还没有附加路由。请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭'
NEED_ROOT = ('需要 root 权限：请用 sudo 执行（sudo /usr/local/sbin/xq-proxyctl on|off|status），'
             '或在 Bash 中使用 xq_proxyon、xq_proxyoff、xq_proxystatus')
INCOMPLETE_OFF = ('上一次关闭没有完成，本功能的残留配置仍在：请执行 xq_proxyoff（sudo xq-proxyctl off）完成清理；'
                  '要开启代理，请在它完成之后再执行 xq_proxyon。')
SYSTEM_STATE = ('systemctl','show','--property=SystemState','--value')
ZONE_LIST = ('-L', '-f', 'ipv4', '--zone', '20262')
CORE_MARK_DELETE = ('-D', '-f', 'ipv4', '--zone', '20262', '--mark', '0x4000000/0x4000000')
# Flows this feature's rules put in the zone without either mark: what the kernel sends from the
# entry for a closed socket (no socket UID, so no core mark), and a late answer of the old entry,
# whose guard put it in the zone unmarked.
SOCKETLESS_FROM_ENTRY = ('tcp      6 117 TIME_WAIT src=127.0.0.1 dst=10.255.255.254 sport=40 dport=41000 '
                         'src=10.255.255.254 dst=127.0.0.1 sport=41000 dport=40 mark=0 zone=20262 use=1')
LATE_OLD_ANSWER = ('udp      17 27 src=127.0.0.1 dst=10.255.255.254 sport=1053 dport=42000 [UNREPLIED] '
                   'src=10.255.255.254 dst=127.0.0.1 sport=42000 dport=1053 mark=0 zone=20262 use=1')
TO_THE_ENTRY = ('udp      17 20 src=127.0.0.1 dst=127.0.0.1 sport=43000 dport=40 [UNREPLIED] '
                'src=127.0.0.1 dst=127.0.0.1 sport=40 dport=43000 mark=0 zone=20262 use=1')
# Someone else's: neither mark, neither entry in either tuple, and its original tuple not to port 53.
FOREIGN_FLOW = ('udp      17 29 src=192.0.2.7 dst=192.0.2.8 sport=5000 dport=6000 [UNREPLIED] '
                'src=192.0.2.8 dst=192.0.2.7 sport=6000 dport=5000 mark=1 zone=20262 use=1')
FOREIGN_IN_ZONE = ('DNS conntrack zone 20262 存在不属于本功能的连接（{} 条）：xq_proxyon 会因此拒绝启用；'
                   'xq_proxyoff 不会删除不属于本功能的连接，请核对它们的来源，或等它们过期')
# What the block-only guard leaves in the zone: it classifies TCP and UDP to port 53 (dns_zone_output)
# and translates and marks nothing. The last ACK of a TCP query whose socket has closed and whose
# mapping it saw deleted, sent through the TUN: neither mark, neither entry, as the kernel lists it
# (tests/netns-check.py, block-only group).
BLOCK_ONLY_LEFTOVER = ('tcp      6 299 ESTABLISHED src=172.30.255.1 dst=203.0.113.53 sport=58726 dport=53 [UNREPLIED] '
                       'src=203.0.113.53 dst=172.30.255.1 sport=53 dport=58726 mark=0 zone=20262 use=1')
# What OFF prints after its status when it has completed, but what is in the DNS zone keeps an ON from it.
ZONE_AFTER_OFF = ('警告：关闭已完成；上面列出的 DNS conntrack zone 问题不影响现在的网络，'
                  '但下一次 xq_proxyon 会因此拒绝启用')
ZONE_KEEPS_ON = 'owned DNS mappings, routes and guard removed, but the DNS conntrack zone keeps the next ON from starting; '
LOCK_BUSY = '另一个 xq-proxyctl 正在执行：等待 60 秒后仍未拿到控制锁 {}；请等它结束后重试'
CONTROLLER_ID = 'controller ' + hashlib.sha256(CONTROLLER.read_bytes()).hexdigest()[:12]


def given(call):
    """A call as the fake kernel records it, as the controller gives it: by the tool's absolute path."""
    paths = {name: path for path, name in TOOLS.items()}
    return [paths.get(call[0], call[0]), *call[1:]]


def sha256(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode()).hexdigest()


class Interrupted(BaseException):
    """The controller stopped where it stood (SIGKILL, a closed terminal): nothing after it runs."""


def marked(entry, bit=DNS_MARK):
    mark = next((part[5:] for part in entry.split() if part.startswith('mark=')), '0')
    return bool(int(mark, 0) & bit)


def original_tuple(entry):
    """(protocol, src, dst, sport, dport) of a conntrack -L line: the first of its two tuples."""
    fields, found = entry.split(), {}
    for field in fields[1:]:
        key, _, value = field.partition('=')
        if key in ('src', 'dst', 'sport', 'dport'):
            found.setdefault(key, value)
    return (fields[0], *(found.get(key) for key in ('src', 'dst', 'sport', 'dport')))


def chains(text):
    """Map each chain of an nft guard text to its stripped, non-empty lines."""
    result, current = {}, None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith('chain ') and line.endswith('{'):
            current = result.setdefault(line.split()[1], [])
        elif line == '}':
            current = None
        elif line and current is not None:
            current.append(line)
    return result


class NoHostAccess:
    """Replaces a host-facing module: any use fails the test instead of escaping."""

    def __init__(self, name):
        self._name = name

    def __getattr__(self, attribute):
        raise AssertionError(f'offline test attempted {self._name}.{attribute}')


class AddressConversions:
    """socket's address conversions: pure functions, which reach nothing outside this process."""
    AF_INET, AF_INET6 = socket.AF_INET, socket.AF_INET6
    inet_aton = staticmethod(socket.inet_aton)
    inet_pton = staticmethod(socket.inet_pton)
    inet_ntop = staticmethod(socket.inet_ntop)


class PureSocket(AddressConversions, NoHostAccess):
    """socket for the controller: its address conversions work, any other use fails the test."""


class PureSubprocess(NoHostAccess):
    """subprocess for the controller: its exception classes, which name a failure and run nothing; any
    other use fails the test (the controller's commands reach the fake kernel through run())."""
    SubprocessError, TimeoutExpired = subprocess.SubprocessError, subprocess.TimeoutExpired


class Clock:
    """time for a bounded wait: sleep() moves monotonic() on instead of waiting."""

    def __init__(self):
        self.now, self.slept, self.on_sleep = 1000.0, [], None

    def time(self):
        return time.time()

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds
        if self.on_sleep:
            self.on_sleep(len(self.slept))


class Euid:
    """os as main() sees it: the real module, but for the effective UID."""

    def __init__(self, euid):
        self.euid = euid

    def __getattr__(self, name):
        return getattr(os, name)

    def geteuid(self):
        return self.euid


class FakeSyslog:
    """Records the controller's journal events instead of writing to /dev/log."""
    LOG_INFO, LOG_WARNING, LOG_ERR = syslog.LOG_INFO, syslog.LOG_WARNING, syslog.LOG_ERR
    LOG_PID, LOG_DAEMON = syslog.LOG_PID, syslog.LOG_DAEMON

    def __init__(self):
        self.idents, self.records = set(), []

    def openlog(self, ident, logoption, facility):
        self.idents.add((ident, logoption, facility))

    def syslog(self, priority, message):
        self.records.append((priority, message))


class FakeResolverNetwork(AddressConversions):
    """socket stand-in for dns_probe: per-server answers, every datagram recorded."""
    SOCK_DGRAM = socket.SOCK_DGRAM

    def __init__(self, answers):
        self.answers, self.sent, self.timeouts = answers, [], []

    def socket(self, family, kind):
        assert (family, kind) == (socket.AF_INET, socket.SOCK_DGRAM)
        return FakeDatagram(self)


class FakeDatagram:
    def __init__(self, network):
        self.network, self.server = network, None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def settimeout(self, value):
        self.network.timeouts.append(value)

    def connect(self, address):
        self.server = address

    def send(self, packet):
        self.network.sent.append((self.server, packet))
        return len(packet)

    def recv(self, size):
        answer = self.network.answers[self.server[0]]
        if isinstance(answer, BaseException):
            raise answer
        return answer(self.network.sent[-1][1])


def dns_answer(flags=0x8180, questions=1, answers=1, same_id=True):
    """Build a reply to the probe's query: header, echoed question, one A record."""
    def build(query):
        ident = query[:2] if same_id else bytes(b ^ 0xff for b in query[:2])
        return (ident + struct.pack('!HHHHH', flags, questions, answers, 0, 0) + query[12:]
                + b'\xc0\x0c\x00\x01\x00\x01\x00\x00\x00\x3c\x00\x04\x5d\xb8\xd7\x0e')
    return build


class FakeKernel:
    """Answers only the exact commands the controller is expected to issue."""

    def __init__(self, conntrack, core, sysctl=None):
        self.conntrack, self.core_path = conntrack, core
        self.calls = []
        self.loads = []                 # rulesets applied with nft -f
        self.core = True
        self.guard = True
        self.link_up = True             # the core's TUN exists, has 172.30.255.1/30 and is up
        # States the TUN passes through, one per "ip -j -4 address show dev xq-tun":
        # None (no such device) or (addresses, up). The last one taken stays.
        self.tun_script = []
        self.on_tun_query = None
        self.sysctl = sysctl            # the fake /proc/sys/net; xq-tun's entries come and go with the TUN
        self.start_limited = False      # systemd refuses to start the unit until reset-failed
        self.rule_delete_error = None   # (returncode, stderr): ip rule del fails and the rule stays
        self.route_delete_error = None  # (returncode, stderr): ip route del fails and the route stays
        self.load_error = None          # stderr of an nft -f that fails after its --check passed
        self.no_ipv6 = False            # booted with ipv6.disable=1: ip has no IPv6 family at all
        self.table = ''                 # nft --stateless listing of inet xq_proxy
        self.foreign_rules = []         # other tables' rules in nft -j list ruleset
        self.zone_entries = []          # conntrack entries in zone 20262
        self.zone_list_error = None
        self.delete_error = None        # (returncode, stderr) for conntrack -D: it fails and deletes nothing
        # Per conntrack -D, as conntrack-tools before 1.4.8 behave: how many it deletes before it
        # stops at an entry gone since its dump, exiting 1. Once used up, deletes complete.
        self.delete_stops = []
        self.delete_result = None       # (returncode, stderr) a complete delete reports instead of its own
        self.on_delete = None
        self.mapping_list_errors = []   # per listing of the mappings: None (it works) or the stderr it fails with
        self.zone_delete_error = None   # (returncode, stderr) for the other deletes in the zone: nothing goes
        self.listening = {'-t': True, '-u': True}
        self.dns_bind = '127.0.0.1:40'
        self.listener_uid = 999         # the UID the core's sockets have (the unit's User=)
        self.foreign_listeners = []     # ss -e lines of other sockets on port 40
        # {inode: [(pid, name), ...]}: who else holds a socket, as /proc shows it. The core's own
        # sockets are the main process's, while it runs and listens.
        self.holders = {}
        self.proc = None                # the fake /proc, written for each listing of the entry
        self.main_pid = '4242'
        # systemd's SystemState, (returncode, stderr) of a failing show, or what run() raises for it
        # (no answer in time, no systemctl to run).
        self.system_state = 'starting'
        self.on_call = None             # called with each command before it is answered (an interruption)
        # The core unit as systemd has loaded it: its capabilities, or (returncode, stderr) of a failing show.
        self.unit_caps = {'AmbientCapabilities': CORE_CAPS, 'CapabilityBoundingSet': CORE_CAPS}
        self.unit_show_error = None
        self.argv = []                  # every command as the controller gave it, before the short names
        self.on_restart = None          # systemd ExecStartPost=+xq-proxyctl attach
        self.on_stop = None
        self.main_routes = [{'dst':'default','gateway':'172.21.32.1','dev':'eth0'},
                            {'dst':'172.21.32.0/20','dev':'eth0'}]
        # The Windows Karing SOCKS5 port, as the controller's handshake probe sees it.
        self.karing_connect_error = None    # raised by connect(), e.g. ConnectionRefusedError
        self.karing_reply = b'\x05\x00'     # reply to the greeting, or an exception raised by recv()
        self.runuser_error = None       # (returncode, stderr): runuser fails before the probe runs
        self.handshakes = []            # one record per executed probe
        self.on_handshake = None
        self.core_check_error = None    # stderr of a failing sing-box check
        self.checked = []               # (path, text) of every configuration given to sing-box check
        self.on_core_check = None
        self.rules4 = [
            {'priority': 0, 'src': 'all', 'table': 'local'},
            {'priority': 18400, 'src': 'all', 'iif': 'xq-tun', 'table': 'main'},
            {'priority': 18401, 'src': 'all', 'uid_start': 999, 'uid_end': 999, 'table': 'main'},
            {'priority': 18402, 'src': 'all', 'table': '20260'},
        ]
        self.rules6 = [{'priority': 0, 'src': 'all', 'table': 'local'},
                       {'priority': 18402, 'src': 'all', 'table': '20260'}]
        self.routes4 = [dict(TUN_ROUTE), dict(BLACKHOLE_ROUTE)]
        self.routes6 = [dict(UNREACHABLE_ROUTE)]

    def forget_routes(self):
        """Without any command: no rule at 18400-18402 and an empty table 20260."""
        self.rules4 = [r for r in self.rules4 if r.get('priority') not in (18400,18401,18402)]
        self.rules6 = [r for r in self.rules6 if r.get('priority') not in (18400,18401,18402)]
        self.routes4 = []
        self.routes6 = []

    def tun_gone(self):
        """The core's TUN disappears, and the kernel drops its route and its sysctl directory."""
        self.link_up = False
        self.routes4 = [route for route in self.routes4 if route.get('dev') != 'xq-tun']
        if self.sysctl:
            shutil.rmtree(self.sysctl/'ipv6'/'conf'/'xq-tun', ignore_errors=True)

    def tun_created(self):
        """A new core's new TUN: no route through it yet, and IPv6 enabled as on any new device."""
        self.tun_gone()
        self.link_up = True
        if self.sysctl:
            switch = self.sysctl/'ipv6'/'conf'/'xq-tun'/'disable_ipv6'
            switch.parent.mkdir(parents=True, exist_ok=True)
            switch.write_text('0\n')

    def clear(self):
        self.core = self.guard = False
        self.tun_gone()
        self.table = ''
        self.forget_routes()
        self.calls.clear()
        self.loads.clear()

    def listed_rules(self, family):
        """ip -N -j rule show: tables by number, whatever names rt_tables gives them."""
        rules = copy.deepcopy(self.rules4 if family == '-4' else self.rules6)
        for rule in rules:
            rule['table'] = {'local': '255', 'main': '254', 'default': '253'}.get(rule['table'], rule['table'])
            if rule.get('iif') == 'xq-tun' and not self.link_up:
                rule['iif_detached'] = None     # how ip prints a rule whose device is gone
        return rules

    def change_rule(self, family, action, words):
        rules = self.rules4 if family == '-4' else self.rules6
        if words[0] != 'pref':
            raise AssertionError('Unexpected simulated ip rule: ' + repr(words))
        wanted, rest = {'priority': int(words[1])}, list(words[2:])
        while rest:
            key, value = rest.pop(0), rest.pop(0)
            if key == 'iif':
                wanted['iif'] = value
            elif key == 'uidrange':
                start, end = value.split('-')
                wanted.update(uid_start=int(start), uid_end=int(end))
            elif key == 'lookup':
                wanted['table'] = value
            else:
                raise AssertionError('Unexpected simulated ip rule selector: ' + repr(words))
        def named(rule):
            # The kernel compares only what the request names; anything else is a wildcard.
            return all(str(rule.get(key)) == str(value) for key, value in wanted.items())
        if action == 'add':
            if any(named(rule) and set(rule) - {'src'} == set(wanted) for rule in rules):
                return 2, 'RTNETLINK answers: File exists'
            rules.append({'priority': wanted['priority'], 'src': 'all',
                          **{key: value for key, value in wanted.items() if key != 'priority'}})
            return 0, ''
        if self.rule_delete_error:
            return self.rule_delete_error
        for index, rule in enumerate(rules):
            if named(rule):
                del rules[index]
                return 0, ''
        return 2, 'RTNETLINK answers: No such file or directory'

    def route_dump(self, family):
        """ip -N -j route show table all: every table by number, route types as RTN_* numbers."""
        dump = [dict(route, table='254') for route in self.main_routes] if family == '-4' else []
        for route in (self.routes4 if family == '-4' else self.routes6):
            shown = dict(route, table='20260')
            kind = shown.pop('type', 'unicast')
            if kind != 'unicast':
                shown['type'] = ROUTE_NUMBERS.get(kind, kind)
            if shown.get('scope') == 'link':
                shown['scope'] = '253'
            dump.append(shown)
        return dump

    def change_route(self, family, action, words):
        routes, default_metric = (self.routes4, 0) if family == '-4' else (self.routes6, 1024)
        words, wanted = list(words), {}
        if words[0] in ('blackhole', 'unreachable'):
            wanted['type'] = words.pop(0)
        if words.pop(0) != 'default' or words[-2:] != ['table', '20260']:
            raise AssertionError('Unexpected simulated ip route: ' + repr((family, action, words)))
        words = words[:-2]
        while words:
            key, value = words.pop(0), words.pop(0)
            if key not in ('dev', 'metric'):
                raise AssertionError('Unexpected simulated ip route word: ' + repr(key))
            wanted[key] = int(value) if key == 'metric' else value
        kind = wanted.get('type', 'unicast')
        if action == 'replace':
            if kind == 'unicast' and wanted.get('dev') == 'xq-tun' and not self.link_up:
                return 2, 'Error: Device for nexthop is not up.'
            metric = wanted.get('metric', default_metric)
            # The kernel replaces the route with the same destination and metric, whatever its type.
            routes[:] = [route for route in routes if route.get('metric', default_metric) != metric]
            new = {'unicast': TUN_ROUTE, 'blackhole': BLACKHOLE_ROUTE, 'unreachable': UNREACHABLE_ROUTE}[kind]
            new = dict(new, **({'dev': wanted['dev']} if 'dev' in wanted else {}))
            if metric:
                new['metric'] = metric
            routes.append(new)
            routes.sort(key=lambda route: route.get('metric', default_metric))
            return 0, ''
        if self.route_delete_error:
            return self.route_delete_error
        for index, route in enumerate(routes):
            if (route.get('dst') == 'default'
                    and ('type' not in wanted or route.get('type', 'unicast') == kind)
                    and ('dev' not in wanted or route.get('dev') == wanted['dev'])
                    and ('metric' not in wanted or route.get('metric', default_metric) == wanted['metric'])):
                del routes[index]
                return 0, ''
        return 2, 'RTNETLINK answers: No such process'

    def tun_addresses(self):
        """ip -j -4 address show dev xq-tun, as the core's TUN is at this moment."""
        if self.on_tun_query:
            self.on_tun_query()
        if self.tun_script:
            state = self.tun_script.pop(0)
            self.link_up = state == TUN_READY
        else:
            state = TUN_READY if self.link_up else None
        if state is None:
            return 1, '', 'Device "xq-tun" does not exist.'
        addresses, up = state
        if not addresses:
            return 0, '[]', ''      # ip -4 lists no device without an IPv4 address
        flags = ['POINTOPOINT', 'MULTICAST', 'NOARP'] + (['UP', 'LOWER_UP'] if up else [])
        info = [{'family': 'inet', 'local': address, 'prefixlen': prefix, 'scope': 'global', 'label': 'xq-tun'}
                for address, prefix in addresses]
        return 0, json.dumps([{'ifindex': 7, 'ifname': 'xq-tun', 'flags': flags, 'mtu': 1280,
                               'addr_info': info}]), ''

    def ruleset(self):
        items = [{'metainfo': {'json_schema_version': 1}}, *self.foreign_rules]
        if self.guard:
            # The controller's own table legitimately sets ct zone and ct mark.
            items += [{'table': {'family': 'inet', 'name': 'xq_proxy', 'handle': 9}},
                      {'rule': {'family': 'inet', 'table': 'xq_proxy', 'chain': 'dns_zone_output',
                                'expr': [{'mangle': {'key': {'ct': {'key': 'zone'}}, 'value': 20262}}]}}]
        return json.dumps({'nftables': items})

    def listen(self, line, *holders):
        """Another socket on port 40, as ss -e lists it, held by these (pid, name) processes."""
        self.foreign_listeners.append(line)
        inode = int(re.search(r' ino:(\d+) ', line).group(1))
        self.holders.setdefault(inode, []).extend(holders)

    def socket_holders(self):
        """{inode: [(pid, name), ...]}: the core's listening sockets, then everybody else's."""
        held = {}
        for transport, inode in (('-u', 3668), ('-t', 3666)):
            if self.core and self.listening[transport]:
                held[inode] = [(int(self.main_pid), 'sing-box')]
        for inode, holders in self.holders.items():
            held.setdefault(inode, []).extend(holders)
        return held

    def write_proc(self):
        """The fake /proc as root reads it: every holder's descriptors, and processes that hold none of them."""
        if self.proc is None:
            return
        shutil.rmtree(self.proc, ignore_errors=True)
        processes = {1: ('systemd', ['/dev/null', 'socket:[1]', 'pipe:[77]'])}
        for inode, holders in self.socket_holders().items():
            for pid, name in holders:
                processes.setdefault(pid, (name, []))[1].append(f'socket:[{inode}]')
        for pid, (name, links) in processes.items():
            (self.proc/str(pid)/'fd').mkdir(parents=True)
            (self.proc/str(pid)/'comm').write_text(name + '\n')
            for number, link in enumerate(links, 3):
                os.symlink(link, self.proc/str(pid)/'fd'/str(number))
        (self.proc/'4000').mkdir()                  # gone: no descriptors left to read
        (self.proc/'sys').mkdir()                   # not a process
        os.symlink('1', self.proc/'self')

    def entry_sockets(self, processes=False):
        """ss -H -l -n -e -t -u sport = :40 as root runs it: the core's sockets, then anyone else's.
        With processes (-p), each line names the processes that hold the socket after its peer."""
        own = []
        for netid, transport, state, inode in (('udp', '-u', 'UNCONN 0      0     ', 3668),
                                               ('tcp', '-t', 'LISTEN 0      4096  ', 3666)):
            if self.core and self.listening[transport]:
                uid = f' uid:{self.listener_uid}' if self.listener_uid else ''     # ss leaves out uid 0
                own.append(f'{netid}   {state} {self.dns_bind} 0.0.0.0:*{uid} ino:{inode} sk:1001 '
                           'cgroup:/system.slice/xq-proxy.service <->')
        lines = own + self.foreign_listeners
        if not processes:
            return lines
        held = self.socket_holders()
        def named(line):
            inode = int(re.search(r' ino:(\d+) ', line).group(1))
            users = ','.join(f'("{name}",pid={pid},fd={fd})' for fd, (pid, name) in enumerate(held.get(inode, []), 9))
            head, tail = re.match(r'(\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+\S+)(.*)', line).groups()
            return head + (f' users:({users})' if users else '') + tail
        return [named(line) for line in lines]

    def socks_probe(self, source):
        """Execute the controller's handshake probe against the simulated Karing port.

        The probe is the Python source the controller hands to runuser. It runs here in
        this process with stand-ins for its only two imports, so no socket is opened.
        """
        attempt = {}
        self.handshakes.append(attempt)
        kernel = self

        class Connection:
            def settimeout(self, value):
                attempt['timeout'] = value

            def sendall(self, data):
                attempt['greeting'] = data

            def recv(self, size):
                if isinstance(kernel.karing_reply, BaseException):
                    raise kernel.karing_reply
                return kernel.karing_reply[:size]

            def close(self):
                attempt['closed'] = True

        def create_connection(address, timeout=None):
            attempt.update(address=address, connect_timeout=timeout)
            if kernel.karing_connect_error:
                raise kernel.karing_connect_error
            return Connection()

        stderr = io.StringIO()
        modules = {'socket': SimpleNamespace(create_connection=create_connection),
                   'sys': SimpleNamespace(stderr=stderr, exit=sys.exit)}

        def importer(name, *args, **kwargs):
            if name not in modules:
                raise AssertionError('handshake probe imported ' + name)
            return modules[name]

        scope = {'__name__': '__main__', '__builtins__': {**vars(builtins), '__import__': importer}}
        try:
            exec(compile(source, '<string>', 'exec'), scope)
        except SystemExit as exit_request:
            status = exit_request.code
            if status is None or isinstance(status, int):
                return status or 0, stderr.getvalue()
            return 1, stderr.getvalue() + str(status) + '\n'
        except Exception as exc:
            # What "python3 -c" prints for an uncaught exception, then exit status 1.
            return 1, stderr.getvalue() + ''.join(
                traceback.format_exception(type(exc), exc, exc.__traceback__.tb_next))
        return 0, stderr.getvalue()

    def run(self, args, *, check=True, data=None):
        self.argv.append(tuple(args))
        if not os.path.isabs(args[0]) or args[0] in TOOLS.values():
            raise AssertionError('command by a bare name, as PATH would find it: ' + repr(args))
        a = (TOOLS.get(args[0], args[0]), *args[1:])
        if self.on_call:
            self.on_call(a, data)
        self.calls.append(a)
        code, stdout, stderr = 0, '', ''
        if self.no_ipv6 and a[:1] == ('ip',) and '-6' in a:
            code, stderr = 2, 'RTNETLINK answers: Address family not supported by protocol'
        elif a == ('systemctl','is-active','--quiet','xq-proxy.service'):
            code = 0 if self.core else 3
        elif a == ('systemctl','stop','xq-proxy.service'):
            if self.on_stop:
                self.on_stop()
            self.core = False
            self.tun_gone()
        elif a == ('systemctl','stop','xq-proxy-boot.service'):
            # Answered as systemd would; what the controller before 2026-11-27 did on every OFF.
            pass
        elif a == SYSTEM_STATE:
            if isinstance(self.system_state, BaseException):
                raise self.system_state
            if isinstance(self.system_state, tuple):
                code, stderr = self.system_state
            else:
                stdout = self.system_state + '\n'
        elif a == ('systemctl','reset-failed','xq-proxy.service'):
            self.start_limited = False
        elif a == ('systemctl','restart','xq-proxy.service'):
            if self.start_limited:
                code, stderr = 1, START_LIMIT_HIT
            else:
                # A new core process with a new TUN; ExecStartPost=+xq-proxyctl attach follows.
                self.core = True
                self.main_pid = str(int(self.main_pid) + 1)
                self.tun_created()
                if self.on_restart:
                    try:
                        self.on_restart()
                    except RuntimeError:
                        # Real systemd reports only a generic job failure for a failed ExecStartPost;
                        # attach()'s own reason reaches the journal, not systemctl's stderr.
                        self.core = False
                        self.tun_gone()
                        code, stderr = 1, ('Job for xq-proxy.service failed because the control process '
                                           'exited with error code.\nSee "systemctl status xq-proxy.service" '
                                           'and "journalctl -xeu xq-proxy.service" for details.')
        elif a == ('systemctl','show','--property=MainPID','--value','xq-proxy.service'):
            stdout = (self.main_pid if self.core else '0') + '\n'
        elif a == UNIT_CAPS:
            if self.unit_show_error:
                code, stderr = self.unit_show_error
            else:
                stdout = ''.join(f'{key}={value}\n' for key, value in self.unit_caps.items())
        elif a == ('nft','list','table','inet','xq_proxy'):
            code = 0 if self.guard else 1
        elif a == ('nft','--stateless','list','table','inet','xq_proxy'):
            code, stdout = (0, self.table) if self.guard else (1, '')
        elif a in (('nft','--check','-f','-'), ('nft','-f','-')):
            text = data or ''
            body = text[len(DELETE_TABLE):] if text.startswith(DELETE_TABLE) else text
            if text.startswith(DELETE_TABLE) and not self.guard:
                code, stderr = 1, 'Error: No such file or directory'
            elif not body.startswith('table inet xq_proxy {') or body.count('{') != body.count('}'):
                code, stderr = 1, 'Error: syntax error'
            elif a[1] == '-f' and self.load_error:
                code, stderr = 1, self.load_error
            elif a[1] == '-f':
                self.loads.append(body)
                self.guard, self.table = True, body
        elif a == ('nft','delete','table','inet','xq_proxy'):
            if not self.guard:
                code, stderr = 1, 'Error: No such file or directory'
            self.guard, self.table = False, ''
        elif a == ('nft','-j','list','ruleset'):
            stdout = self.ruleset()
        elif a == (self.conntrack,'-L','-f','ipv4','--zone','20262'):
            if self.zone_list_error:
                code, stderr = 1, self.zone_list_error
            else:
                stdout = ''.join(entry+'\n' for entry in self.zone_entries)
                stderr = f'conntrack v1.4.8 (conntrack-tools): {len(self.zone_entries)} flow entries have been shown.\n'
        elif a == (self.conntrack, *CONNTRACK_MAPPINGS):
            failure = self.mapping_list_errors.pop(0) if self.mapping_list_errors else None
            if self.zone_list_error or failure:
                code, stderr = 1, self.zone_list_error or failure
            else:
                owned = [entry for entry in self.zone_entries if marked(entry)]
                stdout = ''.join(entry+'\n' for entry in owned)
                stderr = f'conntrack v1.4.8 (conntrack-tools): {len(owned)} flow entries have been shown.\n'
        elif a == (self.conntrack, *CONNTRACK_DELETE):
            owned = [entry for entry in self.zone_entries if marked(entry)]
            if self.delete_error:
                code, stderr = self.delete_error
            elif self.delete_stops:
                for entry in owned[:self.delete_stops.pop(0)]:
                    self.zone_entries.remove(entry)
                code, stderr = 1, DELETE_STOPPED + '\n'
            else:
                self.zone_entries = [entry for entry in self.zone_entries if not marked(entry)]
                # conntrack-tools exits 1 when nothing matched.
                code = 0 if owned else 1
                stderr = f'conntrack v1.4.8 (conntrack-tools): {len(owned)} flow entries have been deleted.\n'
                code, stderr = self.delete_result or (code, stderr)
            if self.on_delete:
                self.on_delete()
        elif a[:6] == (self.conntrack, '-D', '-f', 'ipv4', '--zone', '20262'):
            # The other deletes in the zone: every flow of the core mark, or one flow by its original tuple.
            words = a[6:]
            if words == CORE_MARK_DELETE[5:]:
                gone = [entry for entry in self.zone_entries if marked(entry, CORE_MARK)]
            elif len(words) == 10 and words[0::2] == ('-p', '-s', '-d', '--sport', '--dport'):
                gone = [entry for entry in self.zone_entries if original_tuple(entry) == words[1::2]]
            else:
                raise AssertionError('Unexpected simulated conntrack delete: ' + repr(a))
            if self.zone_delete_error:
                code, stderr = self.zone_delete_error
            else:
                self.zone_entries = [entry for entry in self.zone_entries if entry not in gone]
                code = 0 if gone else 1
                stderr = f'conntrack v1.4.8 (conntrack-tools): {len(gone)} flow entries have been deleted.\n'
        elif a in (SS_ENTRY, SS_WITH_PROCESSES):
            # What root reads in /proc, at the moment ss lists the sockets.
            self.write_proc()
            stdout = ''.join(line+'\n' for line in self.entry_sockets(processes=a == SS_WITH_PROCESSES))
        elif a in (('ip','-N','-j','-4','rule','show'), ('ip','-N','-j','-6','rule','show')):
            stdout = json.dumps(self.listed_rules(a[3]))
        elif a[:3] in (('ip','-4','rule'), ('ip','-6','rule')) and a[3:4] in (('add',), ('del',)):
            code, stderr = self.change_rule(a[1], a[3], a[4:])
        elif a in (('ip','-N','-j','-4','route','show','table','all'),
                   ('ip','-N','-j','-6','route','show','table','all')):
            stdout = json.dumps(self.route_dump(a[3]))
        elif a[:3] in (('ip','-4','route'), ('ip','-6','route')) and a[3:4] in (('replace',), ('del',)):
            code, stderr = self.change_route(a[1], a[3], a[4:])
        elif a == ('ip','-j','-4','route','show','table','main'):
            stdout = json.dumps(self.main_routes)
        elif a == ('ip','-j','-4','route','show','table','main','default'):
            stdout = json.dumps([route for route in self.main_routes if route.get('dst') == 'default'])
        elif a == ('ip','-j','link','show','xq-tun'):
            stdout = json.dumps([{'flags':['UP']}]) if self.link_up else '[]'
        elif a == ('ip','-j','-4','address','show','dev','xq-tun'):
            code, stdout, stderr = self.tun_addresses()
        elif a == ('ip','-j','-4','addr','show','dev','eth0'):
            stdout = json.dumps([{'addr_info':[{'family':'inet','local':'172.21.38.15'}]}])
        elif a[:3] == (self.core_path,'check','-c') and len(a) == 4:
            self.checked.append((a[3], Path(a[3]).read_text()))
            if self.on_core_check:
                self.on_core_check()
            if self.core_check_error:
                code, stderr = 1, self.core_check_error.format(a[3])
        elif a[:7] == ('runuser','-u','xq-proxy','--','/usr/bin/python3','-I','-c') and len(a) == 8:
            if self.on_handshake:
                self.on_handshake()
            code, stderr = self.runuser_error or self.socks_probe(a[7])
        else:
            raise AssertionError('Unexpected simulated command; no process was run: '+repr(a))
        if check and code:
            # As the controller's run() says it: the command as given, by its absolute path.
            raise RuntimeError(' '.join(args) + ': ' + stderr.strip())
        return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='xq-dns-offline-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.proc_root = tempfile.TemporaryDirectory(prefix='xq-dns-offline-proc-')
        self.addCleanup(self.proc_root.cleanup)
        mod = runpy.run_path(str(CONTROLLER), run_name='offline_controller_test')
        self.g = mod['on'].__globals__
        # Unpatched functions: run directly or restored by reset().
        self.original = {name: mod[name] for name in ('attach', 'dns_probe', 'status', 'gateway', 'preflight',
                                                      'guard_text', 'run', 'main')}
        self.state_dir = self.root/'state'
        self.state_dir.mkdir()
        self.resolv = self.root/'etc'/'resolv.conf'
        self.resolv.parent.mkdir()
        self.wsl = self.root/'wsl'/'resolv.conf'
        self.wsl.parent.mkdir()
        self.runtime = self.root/'runtime-enabled'
        self.enabled = self.state_dir/'enabled'
        self.statefile = self.state_dir/'state.json'
        self.config = self.root/'config'/'sing-box.json'
        self.config.parent.mkdir()
        self.core_binary = self.root/'bin'/'sing-box'
        self.core_binary.parent.mkdir()
        self.conntrack = self.root/'bin'/'conntrack'
        self.good = {'kind':'symlink','target':str(self.wsl)}
        self.managed = (self.g['DNS_HEADER']+'\nnameserver 172.30.255.2\noptions timeout:2 attempts:2\n').encode()
        self.reset()

    def reset(self):
        """Build a healthy ON installation as a completed ON and attach leave it."""
        for path in (self.resolv, self.enabled, self.runtime, self.statefile, self.config):
            if path.is_dir() and not path.is_symlink():
                path.rmdir()        # a test made it one
            elif os.path.lexists(path):
                path.unlink()
        self.config.parent.mkdir(exist_ok=True)
        self.wsl.write_text('nameserver 10.255.255.254\n')
        # WSL owns resolv.conf: a link to its generated file (DNS tunneling address on lo).
        self.resolv.symlink_to(self.wsl)
        self.core_binary.write_bytes(b'simulated sing-box 1.14.4\n')
        # Present and executable for the controller's checks; the fake kernel never runs it.
        self.conntrack.write_text('#!/bin/sh\nexit 99\n')
        self.conntrack.chmod(0o755)
        # /proc/sys/net as an attached ON leaves it: the distribution's rp_filter defaults
        # (all=2, eth0=0, as on the host) and IPv6 off on the TUN alone.
        self.sysctl = self.root/'sysctl'
        shutil.rmtree(self.sysctl, ignore_errors=True)
        for name, value in (('ipv4/conf/all/rp_filter', '2'), ('ipv4/conf/default/rp_filter', '2'),
                            ('ipv4/ip_unprivileged_port_start', '1024'),
                            ('ipv4/conf/eth0/rp_filter', '0'), ('ipv6/conf/all/disable_ipv6', '0'),
                            ('ipv6/conf/eth0/disable_ipv6', '0'), ('ipv6/conf/xq-tun/disable_ipv6', '1')):
            (self.sysctl/name).parent.mkdir(parents=True, exist_ok=True)
            (self.sysctl/name).write_text(value + '\n')
        self.kernel = FakeKernel(str(self.conntrack), str(self.core_binary), self.sysctl)
        # The processes and their descriptors, as root reads them in /proc: the fake kernel's,
        # outside the sandbox that world() compares.
        self.kernel.proc = Path(self.proc_root.name)/'proc'
        self.syslog = FakeSyslog()
        self.probe_result, self.probes, self.sleeps = PROBE_OK, [], []
        # Every path the controller uses is one of the temporary ones injected below. The lock
        # directory is the test user's, as it is root's in /run.
        self.lock_dir = self.root/'run-xq-proxyctl'
        shutil.rmtree(self.lock_dir, ignore_errors=True)
        # gateway() and the SOCKS5 preflight are the controller's own: the fake kernel
        # answers their commands and runs the handshake probe against a simulated port.
        self.g.update(STATE=self.state_dir, ENABLED=self.enabled, STATEFILE=self.statefile,
                      RESOLV=self.resolv, WSL_RESOLV=self.wsl, CONF=self.config,
                      CORE=self.core_binary, CONNTRACK=str(self.conntrack), SYSCTL=self.sysctl,
                      PROC=self.kernel.proc,
                      RUNTIME=self.runtime, LOCK_DIR=self.lock_dir, LOCK_OWNER=os.getuid(),
                      run=self.kernel.run, main=self.original['main'],
                      gateway=self.original['gateway'], preflight=self.original['preflight'],
                      pwd=SimpleNamespace(getpwnam=lambda _:SimpleNamespace(pw_uid=999)),
                      guard_text=self.original['guard_text'],
                      status=self.original['status'], dns_probe=self.fake_probe, syslog=self.syslog,
                      time=SimpleNamespace(time=time.time, monotonic=time.monotonic, sleep=self.sleeps.append),
                      socket=PureSocket('socket'), subprocess=PureSubprocess('subprocess'))
        # systemd runs ExecStartPost=+/usr/local/sbin/xq-proxyctl attach after each start.
        self.kernel.on_restart = self.original['attach']
        self.state = {'phase':'active','host':'172.21.32.1','interface':'eth0',
                      'uid':999,'port':4066,'resolver_before':self.good,'activated_at':1.0}
        self.kernel.table = self.g['guard_text'](self.state)
        self.config.write_text(json.dumps(self.g['config'](self.state), indent=2) + '\n')
        # The entry its mappings lead to is recorded by the full guard's load.
        self.state.update(guard_digest=sha256(self.kernel.table), dns_active=True,
                          dns_zone=20262, dns_mark=DNS_MARK, dns_port=40,
                          running_config_digest=sha256(self.config.read_bytes()),
                          running_core_digest=sha256(self.core_binary.read_bytes()))
        # What install_guard records beside the digest: this version's text bound to that listing.
        self.state['guard_source'] = sha256(self.kernel.table + self.state['guard_digest'])
        self.enabled.write_text('on\n')
        self.runtime.write_text('on\n')
        self.save(self.state)

    def save(self, value):
        self.statefile.write_text(json.dumps(value))

    def load_state(self):
        return json.loads(self.statefile.read_text())

    def patch_state(self, **values):
        self.state.update(values)
        self.save(self.state)

    def set_resolver(self, data, mode=0o644):
        """Replace resolv.conf with a regular file, as WSL or a user may do."""
        if os.path.lexists(self.resolv):
            self.resolv.unlink()
        self.resolv.write_bytes(data)
        self.resolv.chmod(mode)

    def resolver_identity(self):
        if not os.path.lexists(self.resolv):
            return None
        info = os.lstat(self.resolv)
        content = os.readlink(self.resolv) if stat.S_ISLNK(info.st_mode) else self.resolv.read_bytes()
        return (info.st_ino, info.st_mtime_ns, info.st_mode, content,
                self.wsl.read_bytes() if self.wsl.exists() else None)

    def fake_probe(self, timeout=4):
        self.probes.append(timeout)
        return self.probe_result

    def conntrack_calls(self):
        return [call for call in self.kernel.calls if call[:1] == (str(self.conntrack),)]

    def file_snapshot(self, data=b'nameserver 9.9.9.9\n', mode=0o640):
        return {'kind':'file','mode':mode,'data':base64.b64encode(data).decode()}

    def capture(self, name, *args, **kwargs):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            result = self.g[name](*args, **kwargs)
        return result, out.getvalue()

    def make_off(self):
        """A clean OFF, as a completed OFF leaves it: nothing of this feature remains."""
        self.enabled.unlink(missing_ok=True)
        self.runtime.unlink(missing_ok=True)
        self.kernel.clear()
        self.state.update(phase='off', dns_active=False)
        self.save(self.state)

    def fresh_install(self):
        """A clean OFF as the installer leaves it: no saved state, no generated configuration."""
        self.make_off()
        self.statefile.unlink()
        self.config.unlink()

    def obsolete_baseline(self, baseline=None, fallback=None):
        """A valid, unmanaged resolver beside a saved baseline and a WSL fallback that are unusable."""
        self.set_resolver(b'# static resolver kept by the user\nnameserver 10.255.255.254\n')
        self.patch_state(resolver_before=baseline or {'kind':'symlink','target':str(self.wsl)})
        if fallback is None:
            self.wsl.unlink()       # WSL no longer generates /mnt/wsl/resolv.conf
        else:
            self.wsl.write_bytes(fallback)

    def switch_state(self):
        """What ON and OFF manage: markers, state, guard, core, routes, configuration, resolver."""
        return (self.resolver_identity(),
                self.statefile.read_bytes() if self.statefile.exists() else None,
                self.enabled.exists(), self.runtime.exists(),
                self.kernel.guard, self.kernel.table, self.kernel.core, self.kernel.link_up,
                copy.deepcopy(self.kernel.rules4), copy.deepcopy(self.kernel.rules6),
                copy.deepcopy(self.kernel.routes4), copy.deepcopy(self.kernel.routes6),
                self.config.read_bytes() if self.config.exists() else None)

    def world(self):
        """switch_state plus every file of the sandbox, so stray temporary files show up too."""
        return (self.switch_state(),
                sorted(str(path.relative_to(self.root)) for path in self.root.rglob('*')))

    def mutations(self):
        """Simulated commands that change kernel or service state; queries and dry runs do not."""
        def read_only(call):
            head, rest = call[0], call[1:]
            if head == 'ip':
                return 'show' in rest
            if head == 'nft':
                return rest in (('list','table','inet','xq_proxy'), ('--stateless','list','table','inet','xq_proxy'),
                                ('-j','list','ruleset'), ('--check','-f','-'))
            if head == 'systemctl':
                return rest[0] in ('is-active', 'show')
            if head == str(self.conntrack):
                return rest[0] == '-L'
            if head == str(self.core_binary):
                return rest[0] == 'check'
            # runuser only ever carries the SOCKS5 handshake probe (see FakeKernel.run).
            return head in ('ss', 'runuser')
        return [call for call in self.kernel.calls if not read_only(call)]

    def call_index(self, matches):
        """Position of the first simulated command accepted by matches."""
        return next(index for index, call in enumerate(self.kernel.calls) if matches(call))

    def handshake_index(self):
        return self.call_index(lambda call: call[0] == 'runuser')

    def core_check_index(self):
        return self.call_index(lambda call: call[:2] == (str(self.core_binary), 'check'))

    def run_entry(self, action, argv=None):
        """Run the controller's own __main__ block with main() reduced to one action.

        main() needs root and the real lock file. Everything around it is the
        controller's real code, executed here in the patched module namespace: the
        printed message, the recovery hint, the journal record and the exit status.
        With argv, main() is the real one, given those arguments.
        """
        tree = ast.parse(CONTROLLER.read_text(), filename=str(CONTROLLER))
        blocks = [node for node in tree.body
                  if isinstance(node, ast.If) and ast.unparse(node.test) == "__name__ == '__main__'"]
        self.assertEqual(len(blocks), 1)
        entry = compile(ast.Module(body=blocks[0].body, type_ignores=[]), str(CONTROLLER), 'exec')
        self.g['main'] = self.original['main'] if argv else lambda: self.g[action]()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(sys, 'argv', argv or sys.argv), self.assertRaises(SystemExit) as caught:
            exec(entry, self.g)
        return caught.exception.code, out.getvalue(), err.getvalue()

    def as_root(self, action):
        """The real main() for one action, as sudo runs it (effective UID 0), on the test's paths."""
        self.g['os'] = Euid(0)
        with mock.patch.object(sys, 'argv', ['xq-proxyctl', action]):
            return self.original['main']()

    def assert_on_refused(self, message):
        """ON must fail with this message before changing anything."""
        before, loads, events = self.world(), len(self.kernel.loads), len(self.syslog.records)
        with self.assertRaisesRegex(RuntimeError, re.escape(message)):
            self.capture('on')
        self.assertEqual(self.world(), before)
        self.assertEqual(len(self.kernel.loads), loads)
        self.assertEqual(len(self.syslog.records), events)
        self.assertFalse([call for call in self.kernel.calls
                          if call[:2] in (('systemctl','restart'), ('systemctl','stop'))])

    def assert_clean_on_refused(self, cause):
        """A clean OFF is exactly as before; the entry point names the cause and gives no OFF hint."""
        before = self.world()
        code, out, err = self.run_entry('on')
        self.assertFalse(self.enabled.exists(), 'a refused first ON left the ON marker behind')
        self.assertFalse(self.kernel.guard, 'a refused first ON left the direct-traffic guard installed')
        self.assertFalse(self.runtime.exists(), 'a refused first ON left the runtime marker behind')
        self.assertEqual(self.mutations(), [])
        self.assertEqual(self.world(), before)
        self.assertEqual((code, out), (1, ''))
        self.assertEqual(err, 'xq-proxy: ' + cause + UNCHANGED + '\n')
        self.assertEqual(self.syslog.records, [(syslog.LOG_ERR, 'controller failed: ' + cause + UNCHANGED)])
        # What was left alone is still a clean OFF.
        result, output = self.capture('status')
        self.assertEqual(result, 0, output)
        self.assertIn('代理状态：已关闭（恢复原网络）', output)
        self.assertNotIn('检查异常', output)

    def real_probe(self, resolver, answers, timeout=4):
        self.set_resolver(resolver)
        network = FakeResolverNetwork(answers)
        self.g['socket'] = network
        return self.original['dns_probe'](timeout=timeout), network

    # Resolver snapshot, restore and recovery: unchanged by the DNS redesign.

    def test_regular_snapshot_roundtrip_preserves_bytes_and_mode(self):
        snapshot = self.file_snapshot(b'# original\nsearch example.test\nnameserver 9.9.9.9\n')
        self.assertTrue(self.g['safe_snapshot'](snapshot))
        self.g['restore_resolver'](snapshot)
        self.assertEqual(self.resolv.read_bytes(),base64.b64decode(snapshot['data']))
        self.assertEqual(stat.S_IMODE(self.resolv.stat().st_mode),0o640)

    def test_relative_symlink_roundtrip_preserves_literal(self):
        target = self.resolv.parent/'dns'/'original'
        target.parent.mkdir()
        target.write_text('nameserver 9.9.9.9\n')
        snapshot = {'kind':'symlink','target':'dns/original'}
        self.assertTrue(self.g['safe_snapshot'](snapshot))
        self.g['restore_resolver'](snapshot)
        self.assertEqual(os.readlink(self.resolv),'dns/original')
        self.assertEqual(self.resolv.read_text(),target.read_text())

    def test_self_and_indirect_self_links_rejected(self):
        self.assertFalse(self.g['safe_snapshot']({'kind':'symlink','target':'resolv.conf'}))
        alias = self.resolv.parent/'alias'
        alias.symlink_to('resolv.conf')
        self.assertFalse(self.g['safe_snapshot']({'kind':'symlink','target':'alias'}))
        parent_alias = self.root/'etc-alias'
        parent_alias.symlink_to(self.resolv.parent)
        self.assertFalse(self.g['safe_snapshot']({'kind':'symlink','target':str(parent_alias/'resolv.conf')}))

    def test_loop_dangling_and_managed_symlink_targets_rejected(self):
        first, second = self.resolv.parent/'first', self.resolv.parent/'second'
        first.symlink_to('second'); second.symlink_to('first')
        for target in ('first','does-not-exist'):
            with self.subTest(target=target):
                self.assertFalse(self.g['safe_snapshot']({'kind':'symlink','target':target}))
        poisoned = self.resolv.parent/'poisoned'
        poisoned.write_bytes(self.managed)
        self.assertFalse(self.g['safe_snapshot']({'kind':'symlink','target':'poisoned'}))

    def test_managed_detection_is_exact_for_nameserver(self):
        self.assertTrue(self.g['managed_dns'](b'nameserver 172.30.255.2 # old TUN\n'))
        self.assertTrue(self.g['managed_dns']((self.g['DNS_HEADER']+'\nnameserver 9.9.9.9\n').encode()))
        self.assertFalse(self.g['managed_dns'](b'nameserver 172.30.255.20\n'))
        self.assertFalse(self.g['managed_dns'](b'# nameserver 172.30.255.2\nnameserver 9.9.9.9\n'))
        self.assertFalse(self.g['safe_snapshot'](self.file_snapshot(self.managed)))

    def test_absent_original_restores_absence(self):
        snapshot = {'kind':'absent'}
        self.assertTrue(self.g['safe_snapshot'](snapshot))
        self.g['restore_resolver'](snapshot)
        self.assertFalse(os.path.lexists(self.resolv))

    def test_malformed_snapshot_rejected(self):
        for value in (None,{}, {'kind':'unknown'}, {'kind':'file','data':'%%%','mode':0o644},
                      {'kind':'file','data':'','mode':-1}, {'kind':'symlink','target':''}):
            with self.subTest(value=value):
                self.assertFalse(self.g['safe_snapshot'](value))

    def test_recovery_prefers_saved_baseline(self):
        snapshot = self.file_snapshot()
        self.assertEqual(self.g['recovery_snapshot']({'resolver_before':snapshot}),snapshot)

    def test_recovery_uses_verified_wsl_fallback(self):
        result = self.g['recovery_snapshot']({'resolver_before':self.file_snapshot(self.managed)})
        self.assertEqual(result,self.good)

    def test_invalid_wsl_fallback_raises_without_guessing(self):
        for data in (self.managed,b'nameserver not-an-ip\n',b'# no DNS servers\n'):
            with self.subTest(data=data):
                self.wsl.write_bytes(data)
                with self.assertRaises(RuntimeError):
                    self.g['recovery_snapshot']({'resolver_before':self.file_snapshot(self.managed)})

    # Guard: DNS interception rules.

    def test_guard_intercepts_application_dns_before_conntrack(self):
        rules = chains(self.g['guard_text'](self.state))
        self.assertEqual(list(rules), ['dns_zone_output', 'core_mark', 'dns_nat_output', 'output', 'forward'])
        zone = rules['dns_zone_output']
        self.assertEqual(zone[0], 'type filter hook output priority raw; policy accept;')
        # First the entry's replies: only the core's sockets may send them, while the kernel's own
        # RST and ICMP error for a missing listener (no socket) still find their mapping. Then the
        # core's sockets leave; every other IPv4 DNS packet, socketless or not, is classified;
        # direct use of the local entry only from a socket.
        self.assertEqual(zone[1:], [
            'ip saddr 127.0.0.1 meta l4proto { tcp, udp } th sport 40 meta skuid != 999 counter drop',
            'ip saddr 127.0.0.1 meta l4proto { tcp, udp } th sport 40 ct zone set 20262',
            'ip saddr 127.0.0.1 icmp type destination-unreachable @th,240,16 40 ct zone set 20262',
            'meta skuid 999 return',
            'meta nfproto ipv4 meta l4proto { tcp, udp } th dport 53 ct zone set 20262',
            'meta skuid != 999 ip daddr 127.0.0.1 meta l4proto { tcp, udp } th dport 40 ct zone set 20262'])
        # After conntrack, every connection a socket of the core begins carries the core mark.
        self.assertEqual(rules['core_mark'], [
            'type filter hook output priority mangle; policy accept;',
            'meta skuid 999 ct direction original ct mark set ct mark | 0x4000000'])
        nat = rules['dns_nat_output']
        self.assertEqual(nat[0], 'type nat hook output priority -100; policy accept;')
        dnat = ('meta nfproto ipv4 meta l4proto { tcp, udp } th dport 53 '
                'ct mark set ct mark | 0x2000000 dnat ip to 127.0.0.1:40')
        self.assertEqual(nat[-1], dnat)
        self.assertIn('ip daddr 127.0.0.1 meta l4proto { tcp, udp } th dport 40 '
                      'ct mark set ct mark | 0x2000000 return', nat)
        # Replies, the core UID and flows outside the owned zone are never translated.
        for rule in ('ct direction reply return', 'meta skuid 999 return', 'ct zone != 20262 return'):
            self.assertLess(nat.index(rule), nat.index(dnat))
        output = rules['output']
        self.assertEqual(output[0], 'type filter hook output priority -10; policy drop;')
        # Translated replies pass first, even to client port 53; untranslated DNS
        # (core UID, IPv6) is still rejected before loopback is accepted.
        self.assertEqual(output[1:4], [
            'oifname "lo" ip saddr 127.0.0.1 meta l4proto { tcp, udp } th sport 40 ct zone 20262 '
            'ct mark & 0x2000000 != 0 ct direction reply counter accept',
            'meta l4proto { tcp, udp } th dport 53 oifname != "xq-tun" counter reject with icmpx type admin-prohibited',
            'oifname "lo" counter accept'])
        # The core's sockets reach Karing; every other socket is refused before what follows, which
        # only takes socketless packets of a flow the core began, to Karing by the physical interface.
        self.assertEqual(output[4:], [
            'meta nfproto ipv4 oifname "xq-tun" counter accept',
            'meta skuid 999 ip daddr 172.21.32.1 tcp dport 4066 counter accept',
            'meta skuid 999 ip daddr 172.21.32.1 meta l4proto udp counter accept',
            'meta skuid != 999 counter reject with icmpx type admin-prohibited',
            'oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 '
            'tcp dport 4066 counter accept',
            'oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 '
            'meta l4proto udp counter accept',
            'oifname "eth0" ip daddr 172.21.32.1 ct direction original ct mark & 0x4000000 != 0 '
            'meta l4proto icmp ct state related counter accept',
            'counter reject with icmpx type admin-prohibited'])
        # Forwarded traffic (a LAN behind this WSL, a container bridge): into the TUN only, back
        # out of it only as part of a flow that went in, and nothing else; never by policy alone.
        forward = [
            'type filter hook forward priority -10; policy drop;',
            'meta nfproto ipv4 oifname "xq-tun" counter accept',
            'meta nfproto ipv4 iifname "xq-tun" ct state established,related counter accept',
            'counter reject with icmpx type admin-prohibited']
        self.assertEqual(rules['forward'], forward)
        self.assertEqual(chains(self.g['guard_text'](self.state, dns_active=False))['forward'], forward)
        # The two marks are distinct bits.
        self.assertEqual((self.g['CORE_MARK'], self.g['CORE_MARK'] & self.g['DNS_MARK']), (CORE_MARK, 0))

    def test_stopping_guard_rejects_new_dns_without_translation(self):
        active = chains(self.g['guard_text'](self.state))
        text = self.g['guard_text'](self.state, dns_active=False)
        stopping = chains(text)
        self.assertNotIn('dns_nat_output', stopping)
        self.assertNotIn('dnat', text)
        zone = stopping['dns_zone_output']
        # New DNS is refused before conntrack; existing mappings stay classified for removal.
        self.assertEqual(zone[1:3], [
            'meta skuid != 999 meta nfproto ipv4 meta l4proto { tcp, udp } th dport 53 '
            'counter reject with icmpx type admin-prohibited',
            'meta skuid != 999 ip daddr 127.0.0.1 meta l4proto { tcp, udp } th dport 40 '
            'counter reject with icmpx type admin-prohibited'])
        self.assertEqual(zone[3:], active['dns_zone_output'][1:])
        # The core keeps its way to Karing, socketless closing packets included.
        for chain in ('core_mark', 'output', 'forward'):
            self.assertEqual(stopping[chain], active[chain])

    # ON.

    def test_fresh_on_does_not_capture_own_dns(self):
        self.make_off()
        self.set_resolver(self.managed)  # stale resolver written by the earlier controller
        self.g['status'] = lambda: 0
        self.capture('on')
        saved = json.loads(self.statefile.read_text())['resolver_before']
        self.assertEqual(saved,self.good)
        # The legacy resolver is migrated back once; ON never points it at the TUN.
        self.assertEqual(os.readlink(self.resolv),str(self.wsl))

    def test_fresh_on_honors_changed_nonmanaged_dns(self):
        self.make_off()
        changed = b'# edited by user while OFF\nnameserver 9.9.9.9\n'
        self.set_resolver(changed, 0o640)
        before = self.resolver_identity()
        self.g['status'] = lambda: 0
        self.capture('on')
        saved = json.loads(self.statefile.read_text())['resolver_before']
        self.assertEqual(saved,self.file_snapshot(changed))
        # WSL and the user keep ownership: ON leaves the file itself untouched.
        self.assertEqual(self.resolver_identity(),before)

    def test_fresh_on_bad_recovery_does_not_enable_guard_or_marker(self):
        self.make_off()
        self.set_resolver(self.managed)
        self.state['resolver_before'] = self.file_snapshot(self.managed)
        self.save(self.state)
        self.wsl.write_bytes(self.managed)
        with self.assertRaisesRegex(RuntimeError, '原 DNS 备份无效'):
            self.capture('on')
        self.assertFalse(self.enabled.exists())
        self.assertFalse(self.runtime.exists())
        self.assertFalse(self.kernel.guard)
        self.assertEqual(self.kernel.loads,[])
        self.assertEqual(self.resolv.read_bytes(),self.managed)

    def test_fresh_on_intercepts_dns_without_writing_resolver(self):
        self.make_off()
        before = self.resolver_identity()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.resolver_identity(), before)
        self.assertIn('代理状态：已开启（WSL 全流量）', output)
        self.assertIn(DNS_TAKEOVER, output)
        self.assertIn(CHECK_OK, output)
        self.assertIn('默认 DNS 连通性：' + PROBE_OK[1], output)
        calls = self.kernel.calls
        # Dependency and ownership checks precede the first change.
        first_change = calls.index(('nft','-f','-'))
        for check in (('nft','-j','list','ruleset'), (str(self.conntrack),'-L','-f','ipv4','--zone','20262'),
                      SS_ENTRY):
            self.assertLess(calls.index(check), first_change)
        self.assertEqual(len(self.kernel.loads), 1)
        self.assertIn('dns_nat_output', chains(self.kernel.table))
        self.assertIn(('systemctl','restart','xq-proxy.service'), calls)
        state = self.load_state()
        self.assertEqual((state['phase'], state['dns_active'], state['dns_zone'], state['dns_mark']),
                         ('active', True, 20262, DNS_MARK))
        self.assertEqual(state['guard_digest'], sha256(self.kernel.table))
        self.assertEqual(state['running_config_digest'], sha256(self.config.read_bytes()))
        self.assertEqual(state['running_core_digest'], sha256(self.core_binary.read_bytes()))
        config = json.loads(self.config.read_text())
        self.assertIn({'type':'direct','tag':'dns-in','listen':'127.0.0.1','listen_port':40}, config['inbounds'])
        self.assertEqual(config['route']['rules'], [{'inbound':'dns-in','action':'hijack-dns'},
                                                    {'inbound':'tun-in','port':53,'action':'hijack-dns'}])
        self.assertEqual(config['dns']['servers'][0]['detour'], 'karing')
        self.assertTrue(self.enabled.exists())
        self.assertTrue(self.runtime.exists())
        self.assertEqual(self.syslog.records, [
            (syslog.LOG_INFO, 'attach completed: TUN routes and local DNS TCP/UDP 40 ready; resolver unchanged'),
            (syslog.LOG_INFO, 'on completed: configuration and default DNS healthy; ' + CONTROLLER_ID)])
        self.assertEqual(self.syslog.idents, {('xq-proxyctl', syslog.LOG_PID, syslog.LOG_DAEMON)})

    def test_repeated_healthy_on_keeps_running_core(self):
        before = self.resolver_identity()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertNotIn(('systemctl','restart','xq-proxy.service'), self.kernel.calls)
        self.assertEqual(self.resolver_identity(), before)
        self.assertEqual(self.load_state()['guard_digest'], sha256(self.kernel.table))
        self.assertEqual(self.syslog.records,
                         [(syslog.LOG_INFO, 'on completed: configuration and default DNS healthy; ' + CONTROLLER_ID)])

    def test_on_restarts_core_unless_running_version_is_verified(self):
        cases = (('controller upgrade without running digests',
                  lambda: [self.state.pop(key) for key in ('running_config_digest', 'running_core_digest')]),
                 ('sing-box binary replaced', lambda: self.core_binary.write_bytes(b'upgraded sing-box\n')),
                 ('core started before the current config', lambda: self.state.update(running_config_digest='0'*64)))
        for label, change in cases:
            with self.subTest(label):
                self.reset()
                change()
                self.save(self.state)
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertIn(('systemctl','restart','xq-proxy.service'), self.kernel.calls)
                state = self.load_state()
                self.assertEqual(state['running_config_digest'], sha256(self.config.read_bytes()))
                self.assertEqual(state['running_core_digest'], sha256(self.core_binary.read_bytes()))

    def test_on_migrates_legacy_tun_resolver_once(self):
        # Upgraded while ON from the controller that rewrote resolv.conf on attach.
        self.set_resolver(self.managed)
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(os.readlink(self.resolv), str(self.wsl))
        migrated = self.resolver_identity()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.resolver_identity(), migrated)

    def test_on_refuses_foreign_conntrack_mark_or_zone_rules(self):
        self.make_off()
        foreign = {
            'ct mark match': [{'match': {'op': '==', 'left': {'ct': {'key': 'mark'}}, 'right': 1}},
                              {'accept': None}],
            'ct zone set': [{'mangle': {'key': {'ct': {'key': 'zone'}}, 'value': 7}}],
            'meta mark from ct mark': [{'mangle': {'key': {'meta': {'key': 'mark'}},
                                                   'value': {'ct': {'key': 'mark'}}}}],
        }
        tables = [('ip', 'mangle', label) for label in foreign] + [('ip', 'xq_proxy', 'ct zone set')]
        for family, table, label in tables:
            with self.subTest(family=family, table=table, rule=label):
                self.kernel.foreign_rules = [{'rule': {'family': family, 'table': table,
                                                       'chain': 'output', 'expr': foreign[label]}}]
                self.assert_on_refused(CT_CONFLICT)
        # Connection-state matches (Docker, ufw) neither read nor set the owned mark or zone.
        self.kernel.foreign_rules = [{'rule': {'family': 'ip', 'table': 'filter', 'chain': 'INPUT', 'expr': [
            {'match': {'op': 'in', 'left': {'ct': {'key': 'state'}}, 'right': ['established', 'related']}},
            {'accept': None}]}}]
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)

    def test_on_refuses_unclear_dns_conntrack_zone(self):
        self.make_off()
        with self.subTest('zone cannot be listed'):
            self.kernel.zone_list_error = 'conntrack v1.4.8 (conntrack-tools): Operation not supported'
            self.assert_on_refused('无法检查 DNS conntrack zone：conntrack v1.4.8 (conntrack-tools): Operation not supported')
            self.kernel.zone_list_error = None
        with self.subTest('owned zone holds a flow that is not this feature\'s'):
            # Neither mark, and neither entry in either of its tuples.
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK), FOREIGN_FLOW]
            self.assert_on_refused('DNS conntrack zone 20262 存在不属于本功能的连接，拒绝启用')
            # status says so as well, as the ON judges it: the one flow, nothing more.
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('检查异常：' + FOREIGN_IN_ZONE.format(1), output)
        with self.subTest('zone in use without recorded ownership'):
            for key in ('dns_zone', 'dns_mark'):
                self.state.pop(key)
            self.save(self.state)
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
            self.assert_on_refused('DNS conntrack zone 20262 已被占用，拒绝启用')
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('代理状态：OFF，但开启会被拒绝', output)
            self.assertIn('检查异常：DNS conntrack zone 20262 已被占用（1 条）：xq_proxyon 会因此拒绝启用；'
                          'xq_proxyoff 不会删除不属于本功能的连接，请核对它们的来源，或等它们过期', output)

    def test_on_adopts_own_marked_dns_flows(self):
        # OFF keeps dns_zone/dns_mark, so flows of the previous ON still in their timeout are ours:
        # mappings, and a flow the core itself began from the entry port (its connection mark alone).
        self.make_off()
        self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK | 0x1), ZONE_ENTRY.format(mark=CORE_MARK)]
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)

    def test_what_this_feature_left_in_the_zone_is_in_nobodys_way_and_goes(self):
        # Neither mark: from the entry for a closed socket, a late answer of the old entry, and a
        # query sent to the entry itself; then a flow the core began from the entry.
        own = [SOCKETLESS_FROM_ENTRY, LATE_OLD_ANSWER, TO_THE_ENTRY, ZONE_ENTRY.format(mark=CORE_MARK)]
        conntrack = str(self.conntrack)
        def zone_deletes():
            return [index for index, call in enumerate(self.kernel.calls)
                    if call[:2] == (conntrack, '-D') and call[1:] != CONNTRACK_DELETE]
        with self.subTest('a clean ON deletes it before its first change'):
            self.make_off()
            self.kernel.zone_entries = list(own)
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            deletes = zone_deletes()
            self.assertTrue(deletes)
            self.assertLess(max(deletes), self.kernel.calls.index(('nft','-f','-')))
            # Each flow without a mark by exactly its original tuple; every flow of the core mark by that mark.
            self.assertEqual([self.kernel.calls[index][1:] for index in deletes], [
                ('-D', '-f', 'ipv4', '--zone', '20262', '-p', 'tcp', '-s', '127.0.0.1', '-d', '10.255.255.254',
                 '--sport', '40', '--dport', '41000'),
                ('-D', '-f', 'ipv4', '--zone', '20262', '-p', 'udp', '-s', '127.0.0.1', '-d', '10.255.255.254',
                 '--sport', '1053', '--dport', '42000'),
                ('-D', '-f', 'ipv4', '--zone', '20262', '-p', 'udp', '-s', '127.0.0.1', '-d', '127.0.0.1',
                 '--sport', '43000', '--dport', '40'),
                CORE_MARK_DELETE])
            self.assertEqual(self.kernel.zone_entries, [])
        with self.subTest('OFF deletes it once its guard is gone, and the next ON starts'):
            self.reset()
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)] + own
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertIn('代理状态：已关闭（恢复原网络）', output)
            deletes = zone_deletes()
            self.assertTrue(deletes)
            self.assertGreater(min(deletes), self.kernel.calls.index(('nft','delete','table','inet','xq_proxy')))
            self.assertEqual(self.kernel.zone_entries, [])
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
        with self.subTest('a delete that does not take: OFF says so, and the OFF it suggests completes'):
            self.reset()
            self.kernel.zone_entries = list(own)
            self.kernel.zone_delete_error = (1, 'conntrack v1.4.8 (conntrack-tools): Operation failed: Device or resource busy')
            with self.assertRaises(RuntimeError) as caught:
                self.capture('off')
            self.assertEqual(str(caught.exception),
                             '清理 DNS conntrack zone 20262 中本功能留下的连接失败：删除 3 轮后仍有 4 条（它们不再影响网络，'
                             '会自行过期）：conntrack v1.4.8 (conntrack-tools): Operation failed: Device or resource busy')
            self.assertFalse(self.kernel.guard)
            self.assertEqual(self.load_state()['phase'], 'disabling')
            result, output = self.capture('status')
            self.assertEqual(result, 1)
            self.assertIn('代理状态：OFF，但存在残留配置', output)
            self.assertIn('建议执行：xq_proxyoff 清理残留配置', output)
            self.kernel.zone_delete_error = None
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual(self.kernel.zone_entries, [])
        with self.subTest('someone else\'s: ON refuses over it, status says so, neither deletes it'):
            self.make_off()
            self.kernel.zone_entries = [SOCKETLESS_FROM_ENTRY, FOREIGN_FLOW]
            self.kernel.calls.clear()
            before = self.world()
            with self.assertRaises(RuntimeError) as caught:
                self.capture('on')
            self.assertEqual(str(caught.exception), 'DNS conntrack zone 20262 存在不属于本功能的连接，拒绝启用；未改变网络')
            self.assertEqual((self.world(), self.mutations()), (before, []))
            self.assertEqual(self.kernel.zone_entries, [SOCKETLESS_FROM_ENTRY, FOREIGN_FLOW])
            result, output = self.capture('status')
            self.assertEqual(result, 1)
            self.assertIn('代理状态：OFF，但开启会被拒绝', output)
            self.assertEqual([line for line in output.splitlines() if line.startswith('检查异常：')],
                             ['检查异常：' + FOREIGN_IN_ZONE.format(1)])
            self.assertIn('建议执行：先处理上面列出的问题（xq_proxyoff 不会删除不属于本功能的连接），再执行 xq_proxyon', output)
            # OFF takes what is its own and leaves the rest: it has completed, and says what is in the way.
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual(output.splitlines()[-1], ZONE_AFTER_OFF)
            self.assertEqual(self.kernel.zone_entries, [FOREIGN_FLOW])
            # Once that has expired, ON starts.
            self.kernel.zone_entries.clear()
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)

    def leftover_in_block_only_window(self):
        """The last ACK of a TCP query whose socket closed while the block-only guard was loaded, sent
        through the TUN: in the zone by the time the full guard replaces that guard, after the checks."""
        def sent(args, data):
            if (args == ('nft','-f','-') and 'dns_nat_output' in chains(data or '') and self.kernel.loads
                    and 'dns_nat_output' not in chains(self.kernel.loads[-1])):
                self.kernel.on_call = None
                self.kernel.zone_entries.append(BLOCK_ONLY_LEFTOVER)
        self.kernel.on_call = sent

    def test_what_the_block_only_guard_leaves_in_the_zone_is_this_features_own(self):
        own = self.g['own_flow']
        with self.subTest('a TCP or UDP flow whose original tuple goes to port 53, whatever its mark'):
            udp = ('udp      17 25 src=172.30.255.1 dst=203.0.113.53 sport=41000 dport=53 [UNREPLIED] '
                   'src=203.0.113.53 dst=172.30.255.1 sport=53 dport=41000 mark=0 zone=20262 use=1')
            for line in (BLOCK_ONLY_LEFTOVER, udp, udp.replace(' mark=0 ', ' mark=1 ')):
                self.assertTrue(own(line), line)
            # Port 53 elsewhere than as the destination of its original tuple, or another protocol: not by this.
            answer = ('udp      17 25 src=203.0.113.53 dst=172.30.255.1 sport=53 dport=41000 [UNREPLIED] '
                      'src=172.30.255.1 dst=203.0.113.53 sport=41000 dport=53 mark=0 zone=20262 use=1')
            sctp = ('sctp     132 3 CLOSED src=172.30.255.1 dst=203.0.113.53 sport=41000 dport=53 [UNREPLIED] '
                    'src=203.0.113.53 dst=172.30.255.1 sport=53 dport=41000 mark=0 zone=20262 use=1')
            for line in (answer, sctp, FOREIGN_FLOW):
                self.assertFalse(own(line), line)
        conntrack = str(self.conntrack)
        # Exactly its original tuple, in the zone.
        delete = (conntrack, '-D', '-f', 'ipv4', '--zone', '20262', '-p', 'tcp', '-s', '172.30.255.1',
                  '-d', '203.0.113.53', '--sport', '58726', '--dport', '53')
        listing = (conntrack, *ZONE_LIST)
        with self.subTest('a clean ON deletes it by its original tuple before its first change, and lists again'):
            self.make_off()
            self.kernel.zone_entries = [BLOCK_ONLY_LEFTOVER]
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            calls = self.kernel.calls
            self.assertEqual([call for call in calls if call[:2] == (conntrack, '-D')], [delete])
            self.assertLess(calls.index(listing, calls.index(delete)), calls.index(('nft','-f','-')))
            self.assertEqual(self.kernel.zone_entries, [])
        with self.subTest('OFF deletes it once its guard is gone, and is off without residue'):
            self.reset()
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK), BLOCK_ONLY_LEFTOVER]
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertIn('代理状态：已关闭（恢复原网络）', output)
            self.assertNotIn('检查异常', output)
            self.assertNotIn(ZONE_AFTER_OFF, output)
            calls = self.kernel.calls
            self.assertGreater(calls.index(delete), calls.index(('nft','delete','table','inet','xq_proxy')))
            self.assertLess(calls.index(delete), calls.index(listing, calls.index(delete)))
            self.assertEqual(self.kernel.zone_entries, [])
            self.assertEqual(self.syslog.records[-1],
                             (syslog.LOG_INFO, 'off completed: owned DNS mappings, routes and guard removed; ' + CONTROLLER_ID))
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
        # Where the block-only guard is loaded while ON: a repair over a lost guard, and an entry move.
        for label, prepare in (('a repair ON', lambda: self.lose_guard('table deleted')),
                               ('an entry move', self.older_controllers_on)):
            with self.subTest(label + ' whose block-only stage leaves one completes, healthy'):
                self.reset()
                prepare()
                self.leftover_in_block_only_window()
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertIn('代理状态：已开启（WSL 全流量）', output)
                self.assertNotIn('检查异常', output)
                self.assertEqual(self.syslog.records[-1],
                                 (syslog.LOG_INFO, 'on completed: configuration and default DNS healthy; ' + CONTROLLER_ID))
                # In nobody's way: kept by a repeated ON, deleted by the next OFF, like the rest of its kind.
                self.assertIn(BLOCK_ONLY_LEFTOVER, self.kernel.zone_entries)
                self.assertEqual(self.capture('status')[0], 0)
                result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertEqual(self.kernel.zone_entries, [])

    def test_someone_elses_flow_in_the_zone_keeps_on_from_starting_but_fails_no_off(self):
        # Neither mark, neither entry, not to port 53: status names it and ON refuses over it. It changes
        # no network and is nothing this feature left: xq_proxyoff and the boot unit complete (exit 0),
        # and say what is in the way of the next ON.
        refused = 'DNS conntrack zone 20262 存在不属于本功能的连接，拒绝启用；未改变网络'
        with self.subTest('status while ON'):
            self.kernel.zone_entries = [FOREIGN_FLOW]
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('检查异常：' + FOREIGN_IN_ZONE.format(1), output)
        with self.subTest('xq_proxyoff'):
            code, out, err = self.run_entry('off')
            self.assertEqual((code, err), (0, ''))
            lines = out.splitlines()
            self.assertEqual(lines[0], '代理状态：OFF，但开启会被拒绝')
            self.assertEqual([line for line in lines if line.startswith('检查异常：')],
                             ['检查异常：' + FOREIGN_IN_ZONE.format(1)])
            self.assertEqual(lines[-1], ZONE_AFTER_OFF)
            self.assertEqual(self.syslog.records[-1], (syslog.LOG_WARNING, 'off completed: ' + ZONE_KEEPS_ON + CONTROLLER_ID))
            self.assertEqual(self.kernel.zone_entries, [FOREIGN_FLOW])
            self.assertFalse(self.kernel.guard)
            self.assertEqual(self.load_state()['phase'], 'off')
        with self.subTest('once OFF: status still fails, ON still refuses, a repeated OFF completes'):
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            self.assertIn('代理状态：OFF，但开启会被拒绝', output)
            self.assertNotIn(ZONE_AFTER_OFF, output)
            self.kernel.calls.clear()
            before = self.world()
            with self.assertRaises(RuntimeError) as caught:
                self.capture('on')
            self.assertEqual(str(caught.exception), refused)
            self.assertEqual((self.world(), self.mutations()), (before, []))
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual(output.splitlines()[-1], ZONE_AFTER_OFF)
        with self.subTest('boot-off at a start of the distribution'):
            self.reset()
            self.kernel.zone_entries = [FOREIGN_FLOW]
            code, out, err = self.boot_off_as_systemd()
            self.assertEqual((code, err), (0, ''))
            self.assertIn('代理状态：OFF，但开启会被拒绝', out)
            self.assertEqual(out.splitlines()[-1], ZONE_AFTER_OFF)
            self.assertFalse(self.enabled.exists())
            self.assertFalse(self.kernel.guard)
            self.assertEqual(self.syslog.records[-1],
                             (syslog.LOG_WARNING, 'boot-off completed: ' + ZONE_KEEPS_ON + CONTROLLER_ID))
            self.assertEqual(self.kernel.zone_entries, [FOREIGN_FLOW])
        with self.subTest('a zone in use that the record does not own'):
            # A record without the zone and mark (lost, or of a controller before them): none of it is known to be ours.
            self.reset()
            for key in ('dns_zone', 'dns_mark'):
                del self.state[key]
            self.save(self.state)
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertIn('检查异常：DNS conntrack zone 20262 已被占用（1 条）', output)
            self.assertEqual(output.splitlines()[-1], ZONE_AFTER_OFF)
        with self.subTest('what is left of this feature still fails OFF, beside it or not'):
            self.reset()
            self.kernel.zone_entries = [FOREIGN_FLOW]
            # The mappings cannot be listed once more at the end: nothing shows that none is left.
            self.kernel.mapping_list_errors = [None, 'conntrack v1.4.8 (conntrack-tools): Operation not permitted']
            result, output = self.capture('off')
            self.assertEqual(result, 1, output)
            self.assertIn('代理状态：OFF，但存在残留配置', output)
            self.assertIn('检查异常：无法列出本功能 DNS conntrack 映射：conntrack v1.4.8 (conntrack-tools): '
                          'Operation not permitted', output)
            self.assertNotIn(ZONE_AFTER_OFF, output)
            self.assertEqual(self.syslog.records[-1],
                             (syslog.LOG_WARNING, 'off completed: residual configuration detected; ' + CONTROLLER_ID))

    def test_on_refuses_foreign_dns_port_listener(self):
        with self.subTest('another process while the core holds 127.0.0.1:40'):
            self.kernel.listen('udp   UNCONN 0      0      0.0.0.0:40 0.0.0.0:* ino:52011 sk:3005 <->', (777, 'dnsmasq'))
            # A repeated ON refuses before re-applying the guard.
            self.assert_on_refused('DNS 端口 40 已被其他进程占用，拒绝启用：udp 0.0.0.0:40 由 dnsmasq（pid 777）'
                                   '以 uid 0 监听')
        with self.subTest('any listener while the service has no main process'):
            self.make_off()
            self.kernel.foreign_listeners.clear()
            self.kernel.holders.clear()
            self.kernel.listen('tcp   LISTEN 0      4096   127.0.0.1:40 0.0.0.0:* uid:1000 ino:52012 sk:3006 <->',
                               (4242, 'python3'))
            self.assert_on_refused('DNS 端口 40 已被其他进程占用，拒绝启用：tcp 127.0.0.1:40 由 python3（pid 4242）'
                                   '以 uid 1000 监听')

    def entry_intruders(self):
        """Sockets on the entry port that are not the core's: how each comes about, and how it is named."""
        def core_shares():
            # The core's own UDP socket, held by a second process as well.
            self.kernel.listening['-u'] = False
            self.kernel.listen('udp   UNCONN 0      0      127.0.0.1:40 0.0.0.0:* uid:999 ino:3668 sk:1002 '
                               'cgroup:/system.slice/xq-proxy.service <->', (4242, 'sing-box'), (4300, 'helper'))
        def imitating_cgroup():
            # Before the core has bound UDP. ss prints a cgroup path as its owner named it, spaces
            # and all, after the socket's own words: here one in a delegated subtree of the user's
            # that reads like the core's process, uid and inode. Nothing holds the socket here
            # (its descriptor only travels in a message).
            self.kernel.listening['-u'] = False
            self.kernel.listen('udp   UNCONN 0      0      127.0.0.1:40 0.0.0.0:* uid:1000 ino:5555 sk:7 '
                               'cgroup:/user.slice/user-1000.slice/user@1000.service/app.slice/x pid=4242,fd=9) '
                               'uid:999 ino:3668 <->')
        def added(line, *holders):
            return lambda: self.kernel.listen(line, *holders)
        return (
            ('another process on the entry', added(FOREIGN_LISTENER, FOREIGN_HOLDER),
             ['udp 127.0.0.1:40 由 dnsmasq（pid 777）以 uid 0 监听']),
            ('IPv6 dual-stack wildcard', added('tcp   LISTEN 0      4096   *:40 *:* uid:1000 ino:52013 sk:3007 '
                                               'cgroup:/user.slice v6only:0 <->', (31337, 'evil')),
             ['tcp *:40 由 evil（pid 31337）以 uid 1000 监听']),
            # Another distribution in this network namespace: no process here holds it, whatever its UID.
            ('a process ss cannot name', added('udp   UNCONN 0      0      0.0.0.0:40 0.0.0.0:* uid:999 '
                                               'ino:52014 sk:3008 <->'),
             ['udp 0.0.0.0:40 由看不到的进程以 uid 999 监听']),
            ('the core shares a socket', core_shares,
             ['udp 127.0.0.1:40 由 sing-box（pid 4242）、helper（pid 4300）以 uid 999 监听']),
            # A process name may imitate the main process; it is only ever a name.
            ('a name that imitates the main process', added(
                'tcp   LISTEN 0      4096   127.0.0.2:40 0.0.0.0:* uid:1000 ino:52015 sk:3009 cgroup:/user.slice <->',
                (777, 'pid=4242,fd=9)')),
             ['tcp 127.0.0.2:40 由 pid=4242,fd=9)（pid 777）以 uid 1000 监听']),
            ('a cgroup path that imitates the core', imitating_cgroup,
             ['udp 127.0.0.1:40 由看不到的进程以 uid 1000 监听']),
            # The same, read from its end, would say uid 999 of a socket that is uid 1000's.
            ('a cgroup path that names another uid', added(
                'udp   UNCONN 0      0      127.0.0.2:40 0.0.0.0:* uid:1000 ino:5556 sk:8 '
                'cgroup:/user.slice/user-1000.slice/user@1000.service/app.slice/y uid:999 ino:1 <->',
                (31337, 'evil')),
             ['udp 127.0.0.2:40 由 evil（pid 31337）以 uid 1000 监听']),
            # The main process with sockets of another UID than the core's on record (e.g. the unit
            # was edited to run as root): not the core's either, and then the entry is incomplete.
            ('the main process as another UID', lambda: setattr(self.kernel, 'listener_uid', 0),
             ['udp 127.0.0.1:40 由 sing-box（pid 4242）以 uid 0 监听',
              'tcp 127.0.0.1:40 由 sing-box（pid 4242）以 uid 0 监听']),
        )

    def test_the_entry_is_the_cores_only_by_its_main_pid_and_uid(self):
        incomplete = '检查异常：本地 DNS TCP/UDP 40 监听不完整'
        for label, intrude, named in self.entry_intruders():
            with self.subTest(label):
                self.reset()
                intrude()
                said = ENTRY_TAKEN + '；'.join(named)
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('检查异常：' + said, output)
                self.assertEqual(incomplete in output, label in ('the core shares a socket',
                                                                 'a cgroup path that imitates the core',
                                                                 'the main process as another UID'))
                self.assertIn(NOT_PROBED, output)
                # ss is never asked for the processes: their names, like a cgroup path, are their owners' words.
                self.assertNotIn(SS_WITH_PROCESSES, self.kernel.calls)
                # A repeated ON refuses before it changes anything, and names them.
                self.assert_on_refused('DNS 端口 40 已被其他进程占用，拒绝启用：' + '；'.join(named))
                # attach gives a started core no route while they are there.
                self.kernel.tun_created()
                self.kernel.calls.clear()
                with self.assertRaises(RuntimeError) as caught:
                    self.original['attach']()
                self.assertEqual(str(caught.exception), said + '；guard 保留，拒绝附加路由')
                self.assertEqual(self.mutations(), [])
                self.assertNotIn(TUN_ROUTE, self.kernel.routes4)
        with self.subTest('the core alone, by both transports on exactly the entry'):
            self.reset()
            self.assertEqual(self.g['dns_entry'](self.load_state()), (True, []))
            result, output = self.capture('status')
            self.assertEqual(result, 0, output)
        with self.subTest('ss cannot list the entry'):
            self.reset()
            original = self.kernel.run
            def failing(args, **kwargs):
                if list(args) == given(SS_ENTRY):
                    self.kernel.calls.append(SS_ENTRY)
                    raise RuntimeError(' '.join(args) + ': Cannot open netlink socket: Protocol not supported')
                return original(args, **kwargs)
            self.g['run'] = failing
            result, output = self.capture('status')
            self.assertEqual(result, 1)
            self.assertIn('检查异常：无法核对本地 DNS 入口 127.0.0.1:40 的监听：' + ' '.join(given(SS_ENTRY))
                          + ': Cannot open netlink socket: Protocol not supported', output)

    def test_attach_refuses_an_intruder_that_binds_while_it_waits(self):
        self.kernel.tun_created()
        self.kernel.listening['-u'] = False     # the core has not bound UDP yet
        def meanwhile(seconds):
            self.sleeps.append(seconds)
            self.kernel.foreign_listeners[:] = [FOREIGN_LISTENER]
            self.kernel.holders[52011] = [FOREIGN_HOLDER]
        self.g['time'] = SimpleNamespace(time=time.time, monotonic=time.monotonic, sleep=meanwhile)
        before = self.statefile.read_bytes()
        with self.assertRaises(RuntimeError) as caught:
            self.original['attach']()
        self.assertEqual(str(caught.exception),
                         ENTRY_TAKEN + 'udp 127.0.0.1:40 由 dnsmasq（pid 777）以 uid 0 监听；guard 保留')
        self.assertEqual(self.sleeps, [0.1])
        # Not recorded as attached: systemd stops this core, and its TUN route goes with its TUN.
        self.assertEqual(self.statefile.read_bytes(), before)
        self.assertEqual(self.syslog.records, [])

    def test_on_without_conntrack_refuses_before_any_change(self):
        for label, remove in (('missing', lambda: self.conntrack.unlink()),
                              ('not executable', lambda: self.conntrack.chmod(0o644))):
            with self.subTest(label):
                self.reset()
                self.make_off()
                remove()
                self.assert_on_refused(NEED_CONNTRACK)
                # Only the read-only classification of the OFF state preceded the refusal.
                self.assertEqual(self.kernel.calls, RESIDUE_PROBES)

    def test_on_without_local_dns_listener_fails_closed(self):
        self.make_off()
        before = self.resolver_identity()
        self.kernel.listening['-u'] = False
        # ON only sees systemd's generic job failure; attach's 40 message is covered by
        # test_attach_waits_briefly_for_both_local_dns_listeners.
        job_failed = '/usr/bin/systemctl restart xq-proxy.service: Job for xq-proxy.service failed'
        with self.assertRaisesRegex(RuntimeError, re.escape(job_failed)) as caught:
            self.capture('on')
        # Past the proof of a clean ON the network has changed, and the message does not say otherwise.
        self.assertNotIn('未改变网络', str(caught.exception))
        # DNS stays translated to the dead local entry: no fallback to the WSL resolver.
        self.assertIn('dns_nat_output', chains(self.kernel.table))
        self.assertTrue(self.enabled.exists())
        self.assertEqual(self.resolver_identity(), before)

    def test_on_with_failing_default_dns_keeps_guard(self):
        self.probe_result = (False, '10.255.255.254: timed out')
        result, output = self.capture('on')
        self.assertEqual(result, 1, output)
        self.assertTrue(self.kernel.guard)
        self.assertTrue(self.enabled.exists())
        self.assertEqual(self.syslog.records[-1],
                         (syslog.LOG_WARNING, 'on completed: health check failed; direct-traffic guard retained; '
                                              + CONTROLLER_ID))

    # Clean OFF → ON: Karing and the configuration are proven before the first change.

    def test_clean_on_with_unreachable_karing_changes_nothing(self):
        cases = (('port closed', {'karing_connect_error': ConnectionRefusedError(111, 'Connection refused')}, REFUSED),
                 ('no answer to connect', {'karing_connect_error': TimeoutError('timed out')}, 'TimeoutError: timed out'),
                 ('silent after connect', {'karing_reply': TimeoutError('timed out')}, 'TimeoutError: timed out'),
                 ('not a SOCKS5 server', {'karing_reply': b'HT'}, 'unexpected SOCKS5 reply 4854'),
                 ('no acceptable method', {'karing_reply': b'\x05\xff'}, 'unexpected SOCKS5 reply 05ff'),
                 ('closed without reply', {'karing_reply': b''}, 'unexpected SOCKS5 reply (connection closed)'))
        for prepare in (self.make_off, self.fresh_install):
            for label, upstream, reason in cases:
                with self.subTest(prepare=prepare.__name__, upstream=label):
                    self.reset()
                    prepare()
                    vars(self.kernel).update(upstream)
                    self.assert_clean_on_refused(KARING_FAILED + reason)
                    (attempt,) = self.kernel.handshakes
                    self.assertEqual((attempt['address'], attempt['connect_timeout']), (('172.21.32.1', 4066), 4))
                    # Karing refused first: no configuration was generated or checked.
                    self.assertEqual(self.kernel.checked, [])

    def test_clean_on_with_rejected_core_config_changes_nothing(self):
        # As sing-box 1.14.4 prints it: colored even on a pipe, naming the file it was given.
        detail = 'decode config at {}: outbounds[0].server_port: json: cannot unmarshal number 70000'
        def no_config_directory():
            self.fresh_install()
            self.config.parent.rmdir()
            # The candidate then goes to the default temporary directory; keep that inside the sandbox.
            scratch = self.root/'tmp'
            scratch.mkdir(exist_ok=True)
            self.addCleanup(setattr, tempfile, 'tempdir', tempfile.tempdir)
            tempfile.tempdir = str(scratch)
        for prepare in (self.make_off, self.fresh_install, no_config_directory):
            with self.subTest(prepare=prepare.__name__):
                self.reset()
                prepare()
                candidates = self.config.parent if self.config.parent.is_dir() else self.root/'tmp'
                self.kernel.core_check_error = '\x1b[31mFATAL\x1b[0m[0000] ' + detail + '\n'
                self.assert_clean_on_refused('代理核心配置未通过 sing-box check：FATAL[0000] '
                                             + detail.format('<待安装的 sing-box.json>'))
                # Karing answered first. Then the core judged, as a candidate that never replaced
                # the installed file, exactly the configuration this ON would have installed.
                self.assertEqual(len(self.kernel.handshakes), 1)
                self.assertLess(self.handshake_index(), self.core_check_index())
                ((path, text),) = self.kernel.checked
                self.assertEqual(Path(path).parent, candidates)
                self.assertNotEqual(Path(path), self.config)
                self.assertFalse(os.path.lexists(path))
                self.assertEqual(json.loads(text), self.g['config']({'host':'172.21.32.1','interface':'eth0'}))

    def test_clean_on_with_unusable_resolver_changes_nothing(self):
        no_ipv4 = '默认 resolver 缺少 IPv4 DNS（IPv6 仍按策略阻断）'
        def dangling():
            self.resolv.unlink()
            self.resolv.symlink_to(self.root/'wsl'/'missing.conf')
        cases = (('IPv6 only', lambda: self.set_resolver(b'nameserver fd00::53\n'), no_ipv4),
                 # glibc asks the first three alone: the IPv4 server after them, never.
                 ('IPv4 only as the fourth', lambda: self.set_resolver(
                     b'nameserver fd00::1\nnameserver fd00::2\nnameserver fd00::3\nnameserver 9.9.9.9\n'), FOURTH_ONLY),
                 # glibc's default would be taken over, but a link to nothing cannot be put back by OFF.
                 ('dangling WSL link', dangling, '当前 DNS 无法安全备份，拒绝开启代理'))
        for label, change, cause in cases:
            with self.subTest(label):
                self.reset()
                self.make_off()
                change()
                self.assert_clean_on_refused(cause)
                # Refused on local evidence: Karing was not contacted and nothing was generated.
                self.assertEqual(self.kernel.handshakes, [])
                self.assertEqual(self.kernel.checked, [])

    def test_clean_on_conflicts_change_nothing_and_say_so(self):
        def no_account(name):
            raise KeyError(f"getpwnam(): name not found: '{name}'")
        foreign_zone = {'rule': {'family': 'ip', 'table': 'mangle', 'chain': 'output',
                                 'expr': [{'mangle': {'key': {'ct': {'key': 'zone'}}, 'value': 7}}]}}
        cases = (
            ('routing table in use', lambda: self.kernel.routes4.append({'dst':'default','dev':'eth9'}),
             'Reserved routing table is already in use'),
            ('TUN subnet routed elsewhere', lambda: self.kernel.main_routes.append({'dst':'172.30.0.0/16','dev':'eth1'}),
             'TUN subnet overlaps an existing route'),
            ('no physical default gateway', lambda: self.kernel.main_routes.pop(0), 'No physical IPv4 default gateway'),
            ('service account missing', lambda: self.g.update(pwd=SimpleNamespace(getpwnam=no_account)),
             '专用账号 xq-proxy 不存在'),
            ('probe cannot run as the service account',
             lambda: setattr(self.kernel, 'runuser_error', (1, 'runuser: cannot set groups: Operation not permitted\n')),
             '无法以 xq-proxy 身份执行 Karing 握手检查：runuser: cannot set groups: Operation not permitted'),
            ('foreign DNS listener', lambda: self.kernel.listen(FOREIGN_LISTENER, FOREIGN_HOLDER), PORT_TAKEN),
            ('foreign conntrack zone rule', lambda: self.kernel.foreign_rules.append(foreign_zone), CT_CONFLICT),
            # This message has always ended with the statement; it is not appended twice.
            ('conntrack missing', lambda: self.conntrack.unlink(), NEED_CONNTRACK[:-len(UNCHANGED)]),
        )
        for label, conflict, cause in cases:
            with self.subTest(label):
                self.reset()
                self.make_off()
                conflict()
                self.assert_clean_on_refused(cause)
                self.assertEqual(self.kernel.checked, [])

    def test_clean_on_proves_karing_and_config_before_first_change(self):
        for prepare in (self.make_off, self.fresh_install):
            with self.subTest(prepare=prepare.__name__):
                self.reset()
                prepare()
                untouched, seen = self.switch_state(), {}
                self.kernel.on_handshake = lambda: seen.setdefault('handshake', self.switch_state())
                self.kernel.on_core_check = lambda: seen.setdefault('core check', self.switch_state())
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                # No marker, state, guard, route or configuration had been written when Karing
                # and the core were consulted.
                self.assertEqual(seen, {'handshake': untouched, 'core check': untouched})
                calls = self.kernel.calls
                first_change = calls.index(self.mutations()[0])
                self.assertEqual(calls[first_change], ('nft','-f','-'))
                # Read-only conflict checks, then Karing, then the core, then the first guard load.
                for check in (('nft','-j','list','ruleset'), (str(self.conntrack),'-L','-f','ipv4','--zone','20262'),
                              SS_ENTRY,
                              ('ip','-j','-4','route','show','table','main')):
                    self.assertLess(calls.index(check), self.handshake_index())
                self.assertLess(self.handshake_index(), self.core_check_index())
                self.assertLess(self.core_check_index(), calls.index(('nft','--check','-f','-')))
                self.assertLess(calls.index(('nft','--check','-f','-')), first_change)
                # One handshake as the service account, with bounded waits.
                (attempt,) = self.kernel.handshakes
                self.assertEqual(attempt, {'address': ('172.21.32.1', 4066), 'connect_timeout': 4, 'timeout': 4,
                                           'greeting': b'\x05\x01\x00', 'closed': True})
                # One check: the candidate the core approved is what was installed afterwards.
                ((path, text),) = self.kernel.checked
                self.assertNotEqual(Path(path), self.config)
                self.assertFalse(os.path.lexists(path))
                self.assertEqual(text, self.config.read_text())
                self.assertTrue(self.enabled.exists())
                self.assertTrue(self.runtime.exists())
                self.assertIn('dns_nat_output', chains(self.kernel.table))
                self.assertEqual(self.load_state()['phase'], 'active')

    # ON with an ON marker or with residue: guard first, as before; a failure removes nothing.

    def test_repeated_on_with_unreachable_karing_keeps_guard(self):
        self.kernel.karing_connect_error = ConnectionRefusedError(111, 'Connection refused')
        installed = self.kernel.table
        code, out, err = self.run_entry('on')
        self.assertEqual((code, out), (1, ''))
        # Both guard loads of a repeated ON (the saved guard first, then the one for the
        # re-detected endpoint) precede the handshake, and the guard stays.
        loads = [index for index, call in enumerate(self.kernel.calls) if call == ('nft','-f','-')]
        self.assertEqual(len(loads), 2)
        self.assertLess(loads[-1], self.handshake_index())
        self.assertTrue(self.kernel.guard)
        self.assertEqual(self.kernel.table, installed)
        self.assertTrue(self.enabled.exists())
        self.assertTrue(self.runtime.exists())
        # The working core and its routes were not touched: the guard loads were the only changes.
        self.assertTrue(self.kernel.core)
        self.assertEqual(self.g['route_issues'](self.load_state()), [])
        self.assertEqual(self.mutations(), [('nft','-f','-')] * 2)
        # The cause is named without a traceback; the recovery hint is still given.
        self.assertEqual(err, 'xq-proxy: ' + KARING_FAILED + REFUSED + '\n' + OFF_HINT + '\n')
        self.assertEqual(self.syslog.records, [(syslog.LOG_ERR, 'controller failed: ' + KARING_FAILED + REFUSED)])
        # Once Karing answers again, the same command completes with the same core process.
        self.kernel.karing_connect_error = None
        self.kernel.calls.clear()
        code, out, err = self.run_entry('on')
        self.assertEqual((code, err), (0, ''))
        self.assertIn('代理状态：已开启（WSL 全流量）', out)
        self.assertNotIn(('systemctl','restart','xq-proxy.service'), self.kernel.calls)

    def test_on_over_residue_stays_guard_first(self):
        def guard_left():       # e.g. an OFF that failed after stopping the core
            self.kernel.guard, self.kernel.table = True, self.g['guard_text'](self.state, dns_active=False)
            self.patch_state(phase='disabling')
        def core_left():
            self.kernel.core = self.kernel.link_up = True
        cases = (('guard table', guard_left), ('running core', core_left),
                 ('legacy TUN resolver', lambda: self.set_resolver(self.managed)))
        for label, residue in cases:
            for karing_up in (False, True):
                with self.subTest(residue=label, karing_up=karing_up):
                    self.reset()
                    self.make_off()
                    residue()
                    # status and ON share one definition of residue.
                    result, output = self.capture('status')
                    self.assertEqual(result, 1)
                    self.assertIn('检查异常：OFF 状态仍有代理核心、防火墙或 TUN DNS 残留', output)
                    core, resolver = self.kernel.core, self.resolver_identity()
                    seen = []
                    self.kernel.on_handshake = lambda: seen.append(
                        (self.enabled.exists(), self.kernel.guard, 'dns_nat_output' in chains(self.kernel.table)))
                    if karing_up:
                        result, output = self.capture('on')
                        self.assertEqual(result, 0, output)
                    else:
                        self.kernel.karing_connect_error = ConnectionRefusedError(111, 'Connection refused')
                        with self.assertRaises(RuntimeError) as caught:
                            self.capture('on')
                        self.assertNotIn('未改变网络', str(caught.exception))
                        # Whatever was left keeps running or stays as it was.
                        self.assertEqual(self.kernel.core, core)
                        self.assertEqual(self.resolver_identity(), resolver)
                        self.assertFalse([call for call in self.kernel.calls if call[:2] in (
                            ('systemctl','restart'), ('systemctl','stop'), ('nft','delete'))])
                    # Marker and guard were in place before Karing was consulted, and remain.
                    self.assertEqual(seen, [(True, True, True)])
                    self.assertTrue(self.enabled.exists())
                    self.assertTrue(self.runtime.exists())
                    self.assertIn('dns_nat_output', chains(self.kernel.table))

    def test_on_over_route_residue_is_refused_without_touching_protection(self):
        for family in ('rules4', 'rules6'):
            for guarded in (False, True):
                with self.subTest(family=family, guarded=guarded):
                    self.reset()
                    self.make_off()
                    getattr(self.kernel, family).append({'priority': 18402, 'table': 20260})
                    if guarded:     # an OFF that failed before removing routes and guard
                        self.kernel.guard, self.kernel.table = True, self.g['guard_text'](self.state, dns_active=False)
                        self.patch_state(phase='disabling')
                    result, output = self.capture('status')
                    self.assertEqual(result, 1)
                    self.assertIn(f'检查异常：OFF 状态仍有 1 条 -{family[-1]} 策略路由残留', output)
                    self.assertIn('建议执行：xq_proxyoff 清理残留配置', output)
                    self.kernel.calls.clear()
                    self.kernel.karing_connect_error = ConnectionRefusedError(111, 'Connection refused')
                    before = self.world()
                    code, _, err = self.run_entry('on')
                    # This feature's own rule without an ON marker: an OFF that has not completed,
                    # named as such, and the way on is that OFF. Nothing is adopted or changed.
                    self.assertEqual(code, 1)
                    self.assertEqual(err, 'xq-proxy: 上一次 xq_proxyoff 没有完成：本功能的策略路由'
                                          f'（-{family[-1]} 1 条）还在；请先执行 xq_proxyoff，再执行 xq_proxyon\n'
                                          + INCOMPLETE_OFF + '\n')
                    self.assertEqual(self.world(), before)
                    self.assertEqual(self.mutations(), [])
                    self.assertEqual(self.kernel.handshakes, [])
        for label, rules4, routes4, said in (
                # Someone else's objects at the reserved priority or in the table: the conflict
                # refusal as it always was, word for word, with this feature's own beside them too.
                ('a rule of someone else at a reserved priority', [{'priority': 18402, 'table': 'main'}], [],
                 'Reserved policy routing priority is already in use'),
                ('ours and someone else\'s', [{'priority': 18402, 'table': 20260},
                                              {'priority': 18401, 'src': 'all', 'table': 'main'}], [],
                 'Reserved policy routing priority is already in use'),
                ('a route of someone else in the table', [{'priority': 18402, 'table': 20260}],
                 [BLACKHOLE_ROUTE, {'dst': '192.0.2.0/24', 'dev': 'eth0', 'scope': 'link', 'flags': []}],
                 'Reserved routing table is already in use'),
                # This feature's own route alone is an OFF that has not completed as well.
                ('the resident blackhole alone', [], [BLACKHOLE_ROUTE],
                 '上一次 xq_proxyoff 没有完成：本功能的路由表 20260 中的路由（-4 1 条）还在；'
                 '请先执行 xq_proxyoff，再执行 xq_proxyon')):
            with self.subTest(label):
                self.reset()
                self.make_off()
                self.kernel.rules4.extend(copy.deepcopy(rules4))
                self.kernel.routes4.extend(copy.deepcopy(routes4))
                self.kernel.calls.clear()
                before = self.world()
                foreign_only = label == 'a rule of someone else at a reserved priority'
                code, _, err = self.run_entry('on')
                self.assertEqual(code, 1)
                # Only someone else's: the clean-OFF path, which says that nothing was changed.
                self.assertEqual(err, 'xq-proxy: ' + said + ('；未改变网络' if foreign_only else '') + '\n'
                                      + ('' if foreign_only else INCOMPLETE_OFF + '\n'))
                self.assertEqual(self.world(), before)
                self.assertEqual(self.mutations(), [])

    def interrupt_at(self, command, when=None):
        """Stop the controller where it would run this command (and when, given what it would be
        fed, says so), as a SIGKILL would: nothing after it runs."""
        def stop(args, data):
            if args == command and (when is None or when(data)):
                self.kernel.on_call = None
                raise Interrupted(' '.join(args))
        self.kernel.on_call = stop

    def test_on_after_an_off_that_did_not_complete_names_it_and_off_completes_it(self):
        # An OFF killed after the core has stopped and the mappings are gone, where the first rule
        # would go: the ON marker is gone already, the block-only guard is loaded, and every rule
        # and route of this feature is left (the TUN route went with the TUN).
        self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
        self.interrupt_at(('ip','-4','rule','del','pref','18400','iif','xq-tun','lookup','main'))
        with self.assertRaises(Interrupted):
            self.capture('off')
        self.assertFalse(self.enabled.exists())
        self.assertEqual(self.load_state()['phase'], 'disabling')
        self.assertTrue(self.kernel.guard)
        self.assertFalse(self.kernel.core)
        self.assertEqual(len(self.kernel.rules4), 4)
        left = ('上一次 xq_proxyoff 没有完成：本功能的策略路由（-4 3 条、-6 1 条）和路由表 20260 中的路由'
                '（-4 1 条、-6 1 条）还在；请先执行 xq_proxyoff，再执行 xq_proxyon')
        with self.subTest('ON refuses, names what is left, and changes nothing'):
            self.kernel.calls.clear()
            before = self.world()
            code, out, err = self.run_entry('on')
            self.assertEqual(code, 1)
            self.assertEqual(err, 'xq-proxy: ' + left + '\n' + INCOMPLETE_OFF + '\n')
            self.assertEqual(self.world(), before)
            self.assertEqual(self.mutations(), [])
            self.assertEqual(self.syslog.records[-1], (syslog.LOG_ERR, 'controller failed: ' + left))
        with self.subTest('status names the residue and OFF as the way'):
            result, output = self.capture('status')
            self.assertEqual(result, 1)
            self.assertIn('代理状态：OFF，但存在残留配置', output)
            self.assertIn('检查异常：OFF 状态仍有 3 条 -4 策略路由残留', output)
            self.assertIn('建议执行：xq_proxyoff 清理残留配置', output)
        with self.subTest('the OFF that is suggested completes, and ON then starts'):
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertFalse(self.kernel.guard)
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            self.assertTrue(self.enabled.exists())

    def test_a_clean_on_stopped_once_its_guard_is_loaded_leaves_a_record_off_cleans_up_by(self):
        for label, prepare in (('after a completed OFF', self.make_off), ('on a fresh install', self.fresh_install)):
            with self.subTest(label):
                self.reset()
                prepare()
                # Killed once the full guard is loaded, before the controller has read it back.
                self.interrupt_at(('nft','--stateless','list','table','inet','xq_proxy'),
                                  when=lambda _: ('nft','-f','-') in self.kernel.calls)
                with self.assertRaises(Interrupted):
                    self.capture('on')
                self.assertIn('dns_nat_output', chains(self.kernel.table))
                state = self.load_state()
                recorded = tuple(state.get(key) for key in ('phase', 'dns_zone', 'dns_mark', 'dns_port'))
                # The loaded guard maps the queries of the moment.
                self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)] * 2
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('检查异常：' + NOT_COMPLETE, output)
                # OFF removes them, as the mappings of this feature they are; the next ON starts.
                result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertIn((str(self.conntrack), *CONNTRACK_DELETE), self.kernel.calls)
                self.assertEqual(self.kernel.zone_entries, [])
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                # Because the record saved before that load named this feature's zone, mark and entry.
                self.assertEqual(recorded, ('starting', 20262, DNS_MARK, 40))

    def test_a_clean_on_stopped_before_its_first_guard_records_its_own_entry(self):
        self.make_off()
        # Killed with the ON marker written, where the first guard would be checked.
        self.interrupt_at(('nft','--check','-f','-'), when=lambda _: self.enabled.exists())
        with self.assertRaises(Interrupted):
            self.capture('on')
        self.assertFalse(self.kernel.guard)
        state = self.load_state()
        recorded = tuple(state.get(key) for key in ('dns_zone', 'dns_mark', 'dns_port'))
        # Nothing of an entry move: no mapping of this record leads anywhere but 127.0.0.1:40.
        result, output = self.capture('status')
        self.assertEqual(result, 1)
        self.assertIn('检查异常：防直连规则表缺失', output)
        self.assertNotIn('1053', output)
        # A repair ON that a listener on the entry refuses: the block-only guard, and still no move.
        self.kernel.listen(FOREIGN_LISTENER, FOREIGN_HOLDER)
        with self.assertRaises(RuntimeError) as caught:
            self.capture('on')
        self.assertEqual(str(caught.exception), PENDING + PORT_TAKEN + '。' + BLOCKING + BLOCKING_WAYS)
        result, output = self.capture('status')
        self.assertNotIn(MOVE_PENDING, output)
        self.assertNotIn('1053', output)
        self.assertEqual(self.load_state().get('dns_port'), 40)
        # Once the listener has gone, ON completes.
        self.kernel.foreign_listeners.clear()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.load_state()['dns_port'], 40)
        # Because the first record named this feature's zone, mark and its own entry.
        self.assertEqual(recorded, (20262, DNS_MARK, 40))

    def test_a_repeated_on_stopped_before_the_guard_of_a_new_endpoint_keeps_the_old_record(self):
        moved = {'dst': 'default', 'gateway': '172.22.48.1', 'dev': 'eth0'}
        def recreated_account():
            # The service account recreated with another UID: the core systemd starts next has it.
            self.g['pwd'] = SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=998))
            def restarted_as_998():
                self.kernel.listener_uid = 998
                self.original['attach']()
            self.kernel.on_restart = restarted_as_998
        for label, change, new in (
                ('the Windows gateway moved', lambda: self.kernel.main_routes.__setitem__(0, moved), '172.22.48.1'),
                ('the core account has another UID', recreated_account, 'meta skuid 998 ')):
            with self.subTest(label):
                self.reset()
                change()
                old = (self.state['host'], self.state['interface'], self.state['uid'])
                guard = self.kernel.table
                # Killed where the guard for the new endpoint would be checked.
                self.interrupt_at(('nft','--check','-f','-'), when=lambda data: new in data)
                with self.assertRaises(Interrupted):
                    self.capture('on')
                result, output = self.capture('status')
                # Not a guard of another controller version: no upgrade has happened. A gateway
                # that is not the one on record is named; the running core of the old UID, the
                # guard and the record still agree with one another.
                self.assertNotIn(STALE_GUARD, output)
                moved_gateway = label == 'the Windows gateway moved'
                self.assertEqual(result, 1 if moved_gateway else 0, output)
                self.assertEqual('检查异常：代理上游与当前 Windows 网关或网卡不一致' in output, moved_gateway)
                # The guard of the old endpoint is loaded (re-applied first), and the record says so.
                state = self.load_state()
                self.assertEqual((state['host'], state['interface'], state['uid']), old)
                self.assertEqual(self.kernel.table, guard)
                self.assertEqual(self.g['guard_condition'](state), 'full')
                # The next ON completes on the new endpoint.
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertIn(new, self.kernel.table)

    # attach (ExecStartPost of xq-proxy.service).

    def test_attach_routes_tun_without_touching_resolver(self):
        for key in ('phase', 'running_config_digest', 'running_core_digest'):
            self.state.pop(key)
        self.save(self.state)
        self.kernel.forget_routes()
        before = self.resolver_identity()
        self.original['attach']()
        self.assertEqual(self.resolver_identity(), before)
        state = self.load_state()
        self.assertEqual(self.g['route_issues'](state), [])
        self.assertEqual(state['phase'], 'active')
        self.assertEqual(state['running_config_digest'], sha256(self.config.read_bytes()))
        self.assertEqual(state['running_core_digest'], sha256(self.core_binary.read_bytes()))
        self.assertEqual(self.syslog.records, [
            (syslog.LOG_INFO, 'attach completed: TUN routes and local DNS TCP/UDP 40 ready; resolver unchanged')])

    def test_attach_waits_briefly_for_both_local_dns_listeners(self):
        for key in ('running_config_digest', 'running_core_digest'):
            self.state.pop(key)
        self.save(self.state)
        for label, change in (('UDP missing', lambda: self.kernel.listening.update({'-u': False})),
                              ('TCP missing', lambda: self.kernel.listening.update({'-t': False})),
                              ('not loopback', lambda: setattr(self.kernel, 'dns_bind', '0.0.0.0:40'))):
            with self.subTest(label):
                self.kernel.listening, self.kernel.dns_bind = {'-t': True, '-u': True}, '127.0.0.1:40'
                change()
                self.sleeps.clear()
                with self.assertRaisesRegex(RuntimeError, re.escape('本地 DNS TCP/UDP 40 未监听；guard 保留')):
                    self.original['attach']()
                self.assertEqual(self.sleeps, [0.1] * 30)
                self.assertTrue(self.kernel.guard)
                self.assertNotIn('running_config_digest', self.load_state())
        self.assertEqual(self.syslog.records, [])

    def test_attach_refuses_to_route_without_guard_table(self):
        # A core restarted by systemd after "nft flush ruleset" must not re-attach unguarded routes.
        self.kernel.guard, self.kernel.table = False, ''
        self.kernel.forget_routes()
        self.kernel.calls.clear()
        with self.assertRaisesRegex(RuntimeError, re.escape('防直连规则表 inet xq_proxy 不存在（可能被 nft flush ruleset 清空）；'
                                                            '拒绝附加路由。请执行 xq_proxyon 重建')):
            self.original['attach']()
        self.assertEqual(self.mutations(), [])
        self.assertEqual((self.kernel.rules4, self.kernel.routes4), ([{'priority': 0, 'src': 'all', 'table': 'local'}], []))
        self.assertEqual(self.syslog.records, [])

    # Guard lost while ON: the block-only guard goes back before anything that may refuse.

    def lose_guard(self, how):
        """While ON, the recorded guard is deleted (nft flush ruleset) or emptied (nft flush chain)."""
        if how == 'table deleted':
            self.kernel.guard, self.kernel.table = False, ''
        else:
            text = self.kernel.table
            start = text.index('      chain output {')
            end = text.index('      }', start)
            self.kernel.table = (text[:start] + '      chain output {\n'
                                 '        type filter hook output priority -10; policy drop;\n' + text[end:])

    def record_blocking_guard(self, phase='repairing'):
        """What a refused repair leaves: the block-only guard loaded and on record, phase repairing.

        With phase active: the shutdown-stage guard of an OFF that stopped with its guard kept,
        on record under an ON marker that a later ON wrote before it was interrupted."""
        text = self.g['guard_text'](self.state, dns_active=False)
        self.kernel.table = text
        self.patch_state(guard_digest=sha256(text), guard_source=sha256(text + sha256(text)),
                         dns_active=False, phase=phase)

    def refusal_causes(self):
        """Read-only checks ON runs before it changes a running installation: the label, how to
        cause the refusal, the cause as a blocking refusal names it, and the check's command."""
        return (('foreign conntrack mark rule', lambda: self.kernel.foreign_rules.append(FOREIGN_MARK_RULE),
                 CT_CONFLICT, ('nft','-j','list','ruleset')),
                # Its own words end in "network unchanged", which a blocking refusal can no longer say.
                ('conntrack missing', lambda: self.conntrack.unlink(), NEED_CONNTRACK[:-len(UNCHANGED)], None),
                ('foreign DNS listener', lambda: self.kernel.listen(FOREIGN_LISTENER, FOREIGN_HOLDER),
                 PORT_TAKEN, SS_ENTRY))

    def test_repair_on_loads_blocking_guard_before_any_check_that_refuses(self):
        for loss, condition in (('table deleted', 'missing'), ('rules altered', 'altered')):
            for label, cause, said, check in self.refusal_causes():
                for core in ('running', 'stopped'):
                    with self.subTest(guard=loss, refused_for=label, core=core):
                        self.reset()
                        if core == 'stopped':       # crashed, or systemd gave up after the start limit
                            self.kernel.core = False
                            self.kernel.tun_gone()
                        self.lose_guard(loss)
                        cause()
                        pid, routes = self.kernel.main_pid, copy.deepcopy(self.kernel.routes4)
                        code, out, err = self.run_entry('on')
                        message = PENDING + said + '。' + BLOCKING + BLOCKING_WAYS
                        # Refused, and it says what holds now; the guard it names is really loaded.
                        self.assertEqual((code, out), (1, ''))
                        self.assertEqual(err, 'xq-proxy: ' + message + '\n' + OFF_HINT + '\n')
                        self.assertNotIn('未改变网络', err)
                        # The first change, and the only one, is the block-only guard: no NAT, new DNS rejected.
                        self.assertEqual(self.mutations(), [('nft','-f','-')])
                        self.assertEqual(self.kernel.loads, [self.g['guard_text'](self.state, dns_active=False)])
                        self.assertNotIn('dns_nat_output', chains(self.kernel.table))
                        if check:
                            self.assertLess(self.kernel.calls.index(('nft','-f','-')), self.kernel.calls.index(check))
                        state = self.load_state()
                        self.assertEqual((state['phase'], state['dns_active'], state['guard_digest']),
                                         ('repairing', False, sha256(self.kernel.table)))
                        self.assertEqual(state['guard_source'], sha256(self.kernel.table + state['guard_digest']))
                        self.assertTrue(self.enabled.exists())
                        # Nothing else was touched: no core start or stop, no route change.
                        self.assertEqual((self.kernel.main_pid, self.kernel.routes4), (pid, routes))
                        self.assertEqual(self.syslog.records, [
                            (syslog.LOG_WARNING, f'guard {condition} while ON: block-only guard loaded before the checks'),
                            (syslog.LOG_ERR, 'controller failed: ' + message)])
                        result, output = self.capture('status')
                        self.assertEqual(result, 1)
                        self.assertIn('代理状态：ON，但配置异常', output)
                        self.assertIn('检查异常：' + PENDING + BLOCKING + '。请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭',
                                      output)
                        self.assertIn('DNS 接管：暂停（防直连规则停在只阻断形态，新 DNS 被拒绝，不是直连）', output)
                        self.assertNotIn('DNS 接管或防直连规则与已安装摘要不匹配', output)

    def test_refused_on_over_the_guard_on_record_changes_nothing(self):
        for label, cause, said, _ in self.refusal_causes():
            with self.subTest('full guard on record', refused_for=label):
                self.reset()
                cause()
                self.assert_on_refused(said)
                with self.assertRaises(RuntimeError) as caught:
                    self.capture('on')
                # The check's own words, as before: nothing was changed, nothing is claimed.
                self.assertEqual(str(caught.exception), NEED_CONNTRACK if label == 'conntrack missing' else said)
                self.assertNotIn(PENDING, str(caught.exception))
            with self.subTest('block-only guard on record', refused_for=label):
                self.reset()
                self.record_blocking_guard()
                cause()
                before, loads, events = self.world(), len(self.kernel.loads), len(self.syslog.records)
                for _ in range(2):      # asked again it is refused again, and still nothing changes
                    with self.assertRaises(RuntimeError) as caught:
                        self.capture('on')
                    self.assertEqual(str(caught.exception), PENDING + said + '。' + BLOCKING + BLOCKING_WAYS)
                    self.assertEqual(self.world(), before)
                    self.assertEqual(len(self.kernel.loads), loads)
                self.assertEqual(len(self.syslog.records), events)
                self.assertEqual(self.mutations(), [])

    def test_on_after_a_refused_repair_completes_it(self):
        for core in ('running', 'stopped'):
            with self.subTest(core=core):
                self.reset()
                if core == 'stopped':
                    self.kernel.core = False
                    self.kernel.tun_gone()
                self.lose_guard('table deleted')
                self.kernel.foreign_rules.append(FOREIGN_MARK_RULE)
                with self.assertRaises(RuntimeError):
                    self.capture('on')
                self.kernel.foreign_rules.clear()       # the reason is gone
                self.kernel.calls.clear()
                pid = self.kernel.main_pid
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertIn('代理状态：已开启（WSL 全流量）', output)
                self.assertNotIn('检查异常', output)
                state = self.load_state()
                self.assertEqual((state['phase'], state['dns_active']), ('active', True))
                self.assertIn('dns_nat_output', chains(self.kernel.table))
                restarts = [call for call in self.kernel.calls if call == RESTART]
                if core == 'running':
                    # The kept core gets nothing new but its guard: same process, no restart.
                    self.assertEqual((restarts, self.kernel.main_pid), ([], pid))
                else:
                    self.assertEqual(len(restarts), 1)
                    self.assertLess(self.kernel.calls.index(RESET_FAILED), self.kernel.calls.index(RESTART))

    def test_off_is_the_other_way_out_of_a_refused_repair(self):
        self.lose_guard('table deleted')
        self.kernel.listen(FOREIGN_LISTENER, FOREIGN_HOLDER)
        with self.assertRaises(RuntimeError):
            self.capture('on')
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertIn('代理状态：已关闭（恢复原网络）', output)
        self.assertFalse(self.kernel.guard)
        self.assertEqual(self.load_state()['phase'], 'off')

    def test_entry_hint_names_the_guard_as_it_is_loaded(self):
        with self.subTest('ON marker, guard lost, the block-only guard cannot be loaded either'):
            self.lose_guard('table deleted')
            self.kernel.load_error = 'Error: Could not process rule: Operation not supported'
            before = self.statefile.read_bytes()
            code, out, err = self.run_entry('on')
            self.assertEqual((code, out), (1, ''))
            self.assertEqual(err, 'xq-proxy: /usr/sbin/nft -f -: Error: Could not process rule: Operation not supported\n'
                             + GUARD_LOST_HINT + '\n')
            self.assertNotIn(OFF_HINT, err)
            self.assertEqual(self.statefile.read_bytes(), before)
        with self.subTest('ExecStartPost after nft flush ruleset'):
            self.reset()
            self.lose_guard('table deleted')
            self.kernel.tun_created()
            code, out, err = self.run_entry('attach')
            self.assertEqual(code, 1)
            self.assertTrue(err.endswith(GUARD_LOST_HINT + '\n'), err)
        with self.subTest('a failure where the state directory cannot be read: no hint, and no traceback'):
            # (An ordinary account never gets this far: see the test of its one message.)
            self.reset()
            def denied():
                raise PermissionError(13, 'Permission denied', '/var/lib/xq-proxy/enabled')
            def failing():
                raise RuntimeError('Usage: xq-proxyctl on|off|status')
            self.g.update(ENABLED=SimpleNamespace(exists=denied), failing=failing)
            code, out, err = self.run_entry('failing')
            self.assertEqual((code, out, err), (1, '', 'xq-proxy: Usage: xq-proxyctl on|off|status\n'))
            self.g['ENABLED'] = self.enabled

    def test_status_calls_takeover_paused_only_while_the_block_only_guard_is_loaded(self):
        paused = 'DNS 接管：暂停（防直连规则停在只阻断形态，新 DNS 被拒绝，不是直连）'
        self.record_blocking_guard()
        result, output = self.capture('status')
        self.assertEqual(result, 1)
        self.assertIn(paused, output)
        for label, change, said in (
                ('edited after it was recorded', lambda: setattr(self.kernel, 'table', self.kernel.table + '# edited\n'),
                 '检查异常：DNS 接管或防直连规则与已安装摘要不匹配'),
                ('deleted', lambda: (setattr(self.kernel, 'guard', False), setattr(self.kernel, 'table', '')),
                 '检查异常：防直连规则表缺失')):
            with self.subTest(label):
                self.reset()
                self.record_blocking_guard()
                change()
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                # What is loaded is no longer known to be the block-only guard, so nothing says it is.
                self.assertNotIn(paused, output)
                self.assertNotIn(BLOCKING, output)
                self.assertIn(said, output)
                self.assertIn('检查异常：' + PENDING + '防直连规则曾丢失，这次修复没有完成。'
                              '请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭', output)

    # attach: only the recorded full guard, only an exactly addressed TUN that is up.

    def test_attach_gives_routes_only_to_the_full_guard_on_record(self):
        cases = (('rules altered', lambda: self.lose_guard('rules altered'),
                  '已加载的防直连规则与记录不一致；拒绝附加路由。请执行 xq_proxyon 重新加载'),
                 ('block-only guard on record', self.record_blocking_guard,
                  PENDING + '防直连规则停在只阻断形态；拒绝附加路由。请执行 xq_proxyon 继续'))
        for label, change, said in cases:
            with self.subTest(label):
                self.reset()
                change()
                self.kernel.tun_created()       # systemd restarted the core: a new TUN without a route
                self.kernel.calls.clear()
                before = self.statefile.read_bytes()
                with self.assertRaises(RuntimeError) as caught:
                    self.original['attach']()
                self.assertEqual(str(caught.exception), said)
                self.assertEqual(self.mutations(), [])
                self.assertNotIn(TUN_ROUTE, self.kernel.routes4)
                self.assertEqual(self.statefile.read_bytes(), before)
                self.assertEqual(self.syslog.records, [])
        with self.subTest('rules an earlier controller version loaded are still routed'):
            self.reset()
            self.state.pop('guard_source')
            self.save(self.state)
            self.kernel.tun_created()
            self.original['attach']()
            self.assertIn(TUN_ROUTE, self.kernel.routes4)

    def test_attach_waits_for_the_exact_address_and_up(self):
        self.kernel.tun_created()
        # The core creates the TUN, gives it its address, and only then sets it up.
        self.kernel.tun_script = [None, ([], False), ([('172.30.255.1', 30)], False), TUN_READY]
        switch = self.sysctl/'ipv6'/'conf'/'xq-tun'/'disable_ipv6'
        seen = []
        self.kernel.on_tun_query = lambda: seen.append(switch.read_text().strip() if switch.exists() else None)
        self.kernel.calls.clear()
        self.sleeps.clear()
        self.original['attach']()
        calls = self.kernel.calls
        queries = [index for index, call in enumerate(calls) if call == TUN_QUERY]
        self.assertEqual(len(queries), 4)
        self.assertEqual(self.sleeps, [0.1] * 3)
        # The route is asked for once, after the TUN was seen up with its address.
        self.assertEqual([call for call in calls if call == TUN_ROUTE_REPLACE], [TUN_ROUTE_REPLACE])
        self.assertLess(queries[-1], calls.index(TUN_ROUTE_REPLACE))
        # IPv6 went off as soon as the device existed, before it was up.
        self.assertEqual(seen, ['0', '0', '1', '1'])
        self.assertEqual(self.g['route_issues'](self.load_state()), [])

    def test_attach_gives_up_naming_what_is_missing(self):
        prefix = '等待约 5 秒后，'
        suffix = '；guard 保留，拒绝附加路由'
        cases = (('never appears', None, '仍查不到 TUN xq-tun（ip 退出码 1：Device "xq-tun" does not exist.）'),
                 ('no IPv4 address', ([], False), 'TUN xq-tun 的 IPv4 地址仍不是唯一的 172.30.255.1/30（现有：无）'),
                 ('another address', ([('172.30.255.5', 30)], True),
                  'TUN xq-tun 的 IPv4 地址仍不是唯一的 172.30.255.1/30（现有：172.30.255.5/30）'),
                 ('a second address', ([('172.30.255.1', 30), ('10.9.9.9', 8)], True),
                  'TUN xq-tun 的 IPv4 地址仍不是唯一的 172.30.255.1/30（现有：172.30.255.1/30、10.9.9.9/8）'),
                 ('never set up', ([('172.30.255.1', 30)], False),
                  'TUN xq-tun 已有地址 172.30.255.1/30，但仍未启用（UP），内核不接受经它的路由'))
        for label, state, missing in cases:
            with self.subTest(label):
                self.reset()
                self.kernel.tun_created()
                self.kernel.tun_script = [state] * 50
                self.kernel.calls.clear()
                self.sleeps.clear()
                before = self.statefile.read_bytes()
                with self.assertRaises(RuntimeError) as caught:
                    self.original['attach']()
                self.assertEqual(str(caught.exception), prefix + missing + suffix)
                self.assertEqual(self.sleeps, [0.1] * 50)
                self.assertEqual(self.mutations(), [])
                self.assertTrue(self.kernel.guard)
                self.assertEqual(self.statefile.read_bytes(), before)

    def test_attach_checks_the_switch_again_before_touching_routes(self):
        self.kernel.tun_created()
        self.kernel.tun_script = [([('172.30.255.1', 30)], False), TUN_READY]
        # OFF begins while attach waits: it removes the marker before it stops the core.
        self.kernel.on_tun_query = lambda: self.enabled.unlink(missing_ok=True)
        self.kernel.calls.clear()
        with self.assertRaises(RuntimeError) as caught:
            self.original['attach']()
        self.assertEqual(str(caught.exception), '关闭操作已开始，拒绝附加路由')
        self.assertEqual(self.mutations(), [])
        self.assertNotIn(TUN_ROUTE, self.kernel.routes4)

    def test_attach_turns_ipv6_off_on_its_own_tun_only(self):
        self.kernel.tun_created()
        switch = self.sysctl/'ipv6'/'conf'/'xq-tun'/'disable_ipv6'
        self.assertEqual(switch.read_text(), '0\n')
        others = {path: path.read_text() for path in self.sysctl.rglob('*') if path.is_file() and path != switch}
        self.original['attach']()
        self.assertEqual(switch.read_text(), '1\n')
        # Nothing else: not all, not default, not eth0, no rp_filter anywhere.
        self.assertEqual({path: path.read_text() for path in self.sysctl.rglob('*')
                          if path.is_file() and path != switch}, others)

    def test_status_reports_tun_ipv6_and_strict_reverse_path_filtering(self):
        def write(name, value):
            (self.sysctl/name).write_text(value + '\n')
        strict = '检查异常：eth0 的反向路径过滤为严格模式（rp_filter=1），会丢弃 Karing 的回包'
        # The kernel applies the larger of all and the interface.
        cases = (('IPv6 back on the TUN', {'ipv6/conf/xq-tun/disable_ipv6': '0'},
                  '检查异常：自有 TUN 的 IPv6 未关闭（内核会向它发送被 guard 拒绝的 IPv6 控制包）'),
                 ('all strict', {'ipv4/conf/all/rp_filter': '1'}, strict),
                 ('eth0 strict', {'ipv4/conf/all/rp_filter': '0', 'ipv4/conf/eth0/rp_filter': '1'}, strict))
        for label, writes, said in cases:
            with self.subTest(label):
                self.reset()
                for name, value in writes.items():
                    write(name, value)
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn(said, output)
                pid = self.kernel.main_pid
                result, output = self.capture('on')
                self.assertNotIn(RESTART, self.kernel.calls)
                self.assertEqual(self.kernel.main_pid, pid)
                if 'rp_filter' in said:
                    # Reported only: ON never writes it, and stays unhealthy until it is changed.
                    self.assertEqual(result, 1)
                    self.assertIn(said, output)
                    for name, value in writes.items():
                        self.assertEqual((self.sysctl/name).read_text(), value + '\n')
                else:
                    self.assertEqual(result, 0, output)
                    self.assertEqual((self.sysctl/'ipv6/conf/xq-tun/disable_ipv6').read_text(), '1\n')
        # eth0 strict under all=2 (the host's default) is loose in effect, and so is not reported.
        for label, values in (('loose everywhere', ('2', '2')), ('off everywhere', ('0', '0')),
                              ('host defaults', ('2', '0')), ('eth0 strict, all loose', ('2', '1'))):
            with self.subTest(label):
                self.reset()
                write('ipv4/conf/all/rp_filter', values[0])
                write('ipv4/conf/eth0/rp_filter', values[1])
                result, output = self.capture('status')
                self.assertEqual(result, 0, output)

    # Routing table 20260: rules and the resident blackhole go in with the guard, before the core.

    def test_blackhole_goes_in_before_the_core_starts_and_outlives_it(self):
        self.make_off()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        calls = self.kernel.calls
        restart = calls.index(RESTART)
        rule_adds = [index for index, call in enumerate(calls) if call[2:4] == ('rule', 'add')]
        self.assertEqual(len(rule_adds), 4)
        # Guard, then the blackhole and every rule, then the core; attach adds the TUN route only.
        self.assertLess(calls.index(('nft','-f','-')), calls.index(BLACKHOLE_REPLACE))
        self.assertLess(calls.index(BLACKHOLE_REPLACE), restart)
        self.assertLess(max(rule_adds), restart)
        self.assertLess(restart, calls.index(TUN_ROUTE_REPLACE))
        self.assertFalse([call for call in calls if call[:1] == ('ip',) and ('del' in call or 'flush' in call)])
        self.assertEqual(self.kernel.routes4, [TUN_ROUTE, BLACKHOLE_ROUTE])
        self.assertEqual(self.kernel.routes6, [UNREACHABLE_ROUTE])
        # The core goes: its TUN and route with it, while the blackhole stays.
        self.kernel.core = False
        self.kernel.tun_gone()
        self.assertEqual(self.kernel.routes4, [BLACKHOLE_ROUTE])
        self.assertEqual(self.g['route_issues'](self.load_state()), ['IPv4 默认路由未正确指向 TUN'])
        # systemd starts it again: attach puts back the TUN route and nothing else.
        self.kernel.core = True
        self.kernel.tun_created()
        self.kernel.calls.clear()
        self.original['attach']()
        self.assertEqual(self.mutations(), [TUN_ROUTE_REPLACE])
        self.assertEqual(self.kernel.routes4, [TUN_ROUTE, BLACKHOLE_ROUTE])

    def test_repair_on_restores_rules_and_routes_in_place(self):
        def drop_rule(family, priority):
            rules = self.kernel.rules4 if family == '-4' else self.kernel.rules6
            rules[:] = [rule for rule in rules if rule.get('priority') != priority]
        cases = (
            ('blackhole deleted', lambda: self.kernel.routes4.remove(BLACKHOLE_ROUTE),
             'IPv4 黑洞回退路由缺失（TUN 消失后 IPv4 不再失败关闭）', [BLACKHOLE_REPLACE]),
            ('TUN route deleted', lambda: self.kernel.routes4.remove(TUN_ROUTE),
             'IPv4 默认路由未正确指向 TUN', [TUN_ROUTE_REPLACE]),
            ('IPv6 unreachable deleted', lambda: self.kernel.routes6.clear(), 'IPv6 不可达路由缺失',
             [('ip','-6','route','replace','unreachable','default','metric','1024','table','20260')]),
            ('TUN return rule deleted', lambda: drop_rule('-4', 18400), 'TUN 返回路由规则缺失或不匹配',
             [('ip','-4','rule','add','pref','18400','iif','xq-tun','lookup','main')]),
            ('core rule deleted', lambda: drop_rule('-4', 18401), '代理用户路由规则缺失或不匹配',
             [('ip','-4','rule','add','pref','18401','uidrange','999-999','lookup','main')]),
            ('IPv4 TUN rule deleted', lambda: drop_rule('-4', 18402), 'IPv4 TUN 路由规则缺失或不匹配',
             [('ip','-4','rule','add','pref','18402','lookup','20260')]),
            ('IPv6 rule deleted', lambda: drop_rule('-6', 18402), 'IPv6 阻断路由规则缺失或不匹配',
             [('ip','-6','rule','add','pref','18402','lookup','20260')]),
            ('table 20260 flushed', lambda: (self.kernel.routes4.clear(), self.kernel.routes6.clear()),
             'IPv4 黑洞回退路由缺失（TUN 消失后 IPv4 不再失败关闭）',
             [BLACKHOLE_REPLACE, ('ip','-6','route','replace','unreachable','default','metric','1024','table','20260'),
              TUN_ROUTE_REPLACE]),
        )
        for label, damage, said, repairs in cases:
            with self.subTest(label):
                self.reset()
                damage()
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('检查异常：' + said, output)
                self.kernel.calls.clear()
                pid = self.kernel.main_pid
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                # The guard is reloaded as always; only the missing piece is added; the core is kept.
                self.assertEqual(self.mutations(), [('nft','-f','-')] * 2 + repairs)
                self.assertEqual(self.kernel.main_pid, pid)
                self.assertEqual(self.g['route_issues'](self.load_state()), [])
                self.assertEqual(self.load_state()['phase'], 'active')

    def test_repair_on_restarts_the_core_only_for_what_a_restart_mends(self):
        def crashed():
            self.kernel.core = False
            self.kernel.tun_gone()
        def readdressed():
            self.kernel.tun_script = [([('172.30.255.5', 30)], True)]
        restarts = (('core not running', crashed),
                    ('TUN with another address', readdressed),
                    ('DNS entry not listening', lambda: self.kernel.listening.update({'-u': False})),
                    ('running core loaded another configuration', lambda: self.patch_state(running_config_digest='0'*64)),
                    ('core binary replaced', lambda: self.core_binary.write_bytes(b'upgraded sing-box\n')),
                    ('Windows gateway moved', lambda: self.kernel.main_routes.__setitem__(
                        0, {'dst':'default','gateway':'172.22.48.1','dev':'eth0'})))
        for label, fault in restarts:
            with self.subTest(label):
                self.reset()
                fault()
                if label == 'DNS entry not listening':
                    # Restarted, the core listens again.
                    self.kernel.on_stop = lambda: self.kernel.listening.update({'-u': True})
                    self.kernel.on_restart = lambda: (self.kernel.listening.update({'-u': True}),
                                                      self.original['attach']())
                pid = self.kernel.main_pid
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                calls = self.kernel.calls
                self.assertEqual([call for call in calls if call == RESTART], [RESTART])
                self.assertLess(calls.index(RESET_FAILED), calls.index(RESTART))
                self.assertNotEqual(self.kernel.main_pid, pid)
        with self.subTest('a resolver without IPv4 DNS is reported, never restarted away'):
            self.reset()
            self.set_resolver(b'nameserver fd00::53\n')
            pid = self.kernel.main_pid
            result, output = self.capture('on')
            self.assertEqual(result, 1)
            self.assertIn('检查异常：默认 resolver 缺少 IPv4 DNS（IPv6 仍按策略阻断）', output)
            self.assertNotIn(RESTART, self.kernel.calls)
            self.assertEqual(self.kernel.main_pid, pid)

    def test_on_clears_a_start_limit_before_it_starts_the_core(self):
        # Without reset-failed the simulated systemd refuses, as the real one does after StartLimitBurst.
        self.kernel.start_limited = True
        self.assertEqual(self.kernel.run(given(RESTART), check=False).stderr, START_LIMIT_HIT)
        for prepare in ('clean OFF', 'stopped core while ON'):
            with self.subTest(prepare):
                self.reset()
                if prepare == 'clean OFF':
                    self.make_off()
                else:
                    self.kernel.core = False
                    self.kernel.tun_gone()
                self.kernel.start_limited = True
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                calls = self.kernel.calls
                self.assertLess(calls.index(RESET_FAILED), calls.index(RESTART))
                self.assertTrue(self.kernel.core)

    def test_on_replaces_only_its_own_rule_for_a_changed_core_uid(self):
        # The service account was recreated with another UID: the old rule is ours and goes.
        self.g['pwd'] = SimpleNamespace(getpwnam=lambda _: SimpleNamespace(pw_uid=998))
        # The running core still has the old UID; the one systemd starts next has the new one.
        def restarted_as_998():
            self.kernel.listener_uid = 998
            self.original['attach']()
        self.kernel.on_restart = restarted_as_998
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual([rule for rule in self.kernel.rules4 if rule['priority'] == 18401],
                         [{'priority': 18401, 'src': 'all', 'uid_start': 998, 'uid_end': 998, 'table': 'main'}])
        self.assertIn(RESTART, self.kernel.calls)
        # A rule at 18401 that is not ours is never overwritten.
        self.reset()
        self.kernel.rules4[2] = {'priority': 18401, 'src': 'all', 'uid_start': 1000, 'uid_end': 1000, 'table': 'main'}
        with self.assertRaisesRegex(RuntimeError, re.escape('策略路由优先级 18401（-4）已有不属于本功能或被改动的规则；'
                                                            'guard 保留，拒绝覆盖')):
            self.capture('on')
        self.assertIn({'priority': 18401, 'src': 'all', 'uid_start': 1000, 'uid_end': 1000, 'table': 'main'},
                      self.kernel.rules4)
        self.assertTrue(self.kernel.guard)

    def test_status_says_what_the_loaded_guard_does_with_dns(self):
        """The record says the full guard is loaded; the DNS line follows what the kernel holds."""
        listing = ('nft','--stateless','list','table','inet','xq_proxy')
        def block_only():
            # Loaded by something else than an ON that recorded it (an OFF's first step, by hand).
            self.kernel.table = self.g['guard_text'](self.state, dns_active=False)
        def deleted():
            self.kernel.guard, self.kernel.table = False, ''
        def edited():
            self.kernel.table = self.kernel.table.replace('oifname "lo" counter accept', 'oifname "lo" accept')
        def unlistable():
            edited()
            listed = []
            def second_listing_fails(args, data):
                if args == listing:
                    listed.append(args)
                    if len(listed) == 2:
                        raise RuntimeError(' '.join(args) + ': Error: cache initialization failed: Device or resource busy')
            self.kernel.on_call = second_listing_fails
        cases = (
            ('the full guard on record', lambda: None, DNS_TAKEOVER),
            ('the block-only form loaded instead', block_only,
             'DNS 接管：未生效（已加载的防直连规则与记录不符，其中没有 DNS 改写链 dns_nat_output：'
             '新 DNS 不会被改写到 127.0.0.1:40）'),
            ('the table deleted', deleted, 'DNS 接管：无（防直连规则表缺失，DNS 可能正在直连）'),
            ('a rule edited, the DNS chain still there', edited,
             'DNS 接管：未知（已加载的防直连规则与记录不符；其中有 DNS 改写链 dns_nat_output，但无法确认它改写到哪里）'),
            ('edited, and it cannot be listed again', unlistable,
             'DNS 接管：未知（已加载的防直连规则与记录不符，且无法列出）'))
        for label, change, said in cases:
            with self.subTest(label):
                self.reset()
                change()
                result, output = self.capture('status')
                self.assertEqual(result, 0 if label == 'the full guard on record' else 1, output)
                self.assertEqual([line for line in output.splitlines() if line.startswith('DNS 接管：')], [said])
                self.kernel.on_call = None

    # The record of the loaded guard is bound to the rules this version generates.

    def test_guard_of_another_controller_version_is_reported_and_reloaded_in_place(self):
        def newer_rules():
            # This controller now generates other rules than the ones still loaded.
            older = self.original['guard_text']
            self.g['guard_text'] = lambda s, dns_active=True: older(s, dns_active).replace(
                'chain forward {', 'chain forward {\n        # newer revision', 1)
        cases = (('state written before guard_source existed', lambda: self.state.pop('guard_source')),
                 ('controller upgraded, older rules still loaded', newer_rules))
        for label, change in cases:
            with self.subTest(label):
                self.reset()
                change()
                self.save(self.state)
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertEqual([line for line in output.splitlines() if line.startswith('检查异常：')],
                                 ['检查异常：' + STALE_GUARD])
                pid = self.kernel.main_pid
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertNotIn(RESTART, self.kernel.calls)
                self.assertEqual(self.kernel.main_pid, pid)
                self.assertEqual(self.kernel.table, self.g['guard_text'](self.load_state()))
                state = self.load_state()
                self.assertEqual(state['guard_source'], sha256(self.kernel.table + state['guard_digest']))
        for from_boot in (False, True):
            with self.subTest('never in the way of OFF', boot=from_boot):
                self.reset()
                self.state.pop('guard_source')
                self.save(self.state)
                result, output = self.capture('off', from_boot=from_boot)
                self.assertEqual(result, 0, output)
                self.assertFalse(self.kernel.guard)
                self.assertFalse(self.enabled.exists())

    # OFF and boot-off.

    def test_off_restores_stale_managed_dns_without_marker_or_guard(self):
        self.make_off()
        self.set_resolver(self.managed)
        result, output = self.capture('off')
        self.assertEqual(result,0,output)
        self.assertTrue(self.resolv.is_symlink())
        self.assertEqual(os.readlink(self.resolv),str(self.wsl))

    def test_repeated_off_preserves_user_dns(self):
        self.make_off()
        self.set_resolver(self.managed)
        self.capture('off')
        edited = b'nameserver 9.9.9.9\nsearch my.example\n'
        self.set_resolver(edited)
        result, output = self.capture('off')
        self.assertEqual(result,0,output)
        self.assertEqual(self.resolv.read_bytes(),edited)
        self.assertFalse(self.resolv.is_symlink())

    def test_route_only_off_cleanup_preserves_nonmanaged_dns(self):
        self.make_off()
        edited = b'nameserver 9.9.9.9\nsearch changed.example\n'
        self.set_resolver(edited)
        self.kernel.rules4.append({'priority':18402,'table':20260})
        self.kernel.routes4 = [{'dst':'default','dev':'xq-tun'}]
        result, output = self.capture('off')
        self.assertEqual(result,0,output)
        self.assertEqual(self.resolv.read_bytes(),edited)
        self.assertFalse(any(r.get('priority')==18402 for r in self.kernel.rules4))
        # Nothing was translated since the last clean OFF: the mappings are only listed, and none deleted.
        self.assertEqual({call[1] for call in self.conntrack_calls()}, {'-L'})

    def test_off_invalid_restore_retains_running_core_and_guard(self):
        self.state['resolver_before'] = self.file_snapshot(self.managed)
        self.save(self.state)
        self.wsl.write_bytes(self.managed)
        with self.assertRaisesRegex(RuntimeError, '原 DNS 备份无效'):
            self.capture('off')
        self.assertTrue(self.enabled.exists())
        self.assertTrue(self.kernel.core)
        self.assertTrue(self.kernel.guard)
        self.assertNotIn(('systemctl','stop','xq-proxy.service'),self.kernel.calls)
        self.assertNotIn(('nft','delete','table','inet','xq_proxy'),self.kernel.calls)
        # The DNS shutdown stage has not started either.
        self.assertEqual(self.kernel.loads,[])
        self.assertEqual(self.conntrack_calls(),[])
        self.assertEqual(self.load_state()['phase'],'active')

    def test_off_stops_new_dns_before_core_and_removes_owned_mappings(self):
        observed = []
        self.kernel.on_stop = lambda: observed.append(
            (self.enabled.exists(), self.load_state()['phase'], 'dns_nat_output' in chains(self.kernel.table)))
        self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
        before = self.resolver_identity()
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertIn('代理状态：已关闭（恢复原网络）', output)
        self.assertNotIn('DNS 接管', output)
        self.assertEqual(self.probes, [])
        calls = self.kernel.calls
        delete = (str(self.conntrack), *CONNTRACK_DELETE)
        first_route_delete = ('ip','-4','rule','del','pref','18400','iif','xq-tun','lookup','main')
        steps = [calls.index(step) for step in (('nft','-f','-'), ('systemctl','stop','xq-proxy.service'), delete,
                                                first_route_delete, ('nft','delete','table','inet','xq_proxy'))]
        self.assertEqual(steps, sorted(steps))
        # Every rule and route of this feature is gone, the resident blackhole included.
        self.assertEqual(self.kernel.rules4, [{'priority': 0, 'src': 'all', 'table': 'local'}])
        self.assertEqual(self.kernel.rules6, [{'priority': 0, 'src': 'all', 'table': 'local'}])
        self.assertEqual((self.kernel.routes4, self.kernel.routes6), ([], []))
        # When the core stops, systemd cannot restart it and no new DNS is translated.
        self.assertEqual(observed, [(False, 'disabling', False)])
        self.assertIn('meta skuid != 999 meta nfproto ipv4 meta l4proto { tcp, udp } th dport 53 '
                      'counter reject with icmpx type admin-prohibited', chains(self.kernel.loads[0])['dns_zone_output'])
        # Only this feature's mappings are deleted; the host conntrack table is never flushed.
        # They are listed, deleted, and shown to be gone by listing again. Once the guard is gone
        # the zone is listed for what else of this feature is left (nothing here); the status of
        # the completed OFF then lists what is left of the mappings and what would keep an ON
        # from the zone: nothing.
        mappings, zone = (str(self.conntrack), *CONNTRACK_MAPPINGS), (str(self.conntrack), *ZONE_LIST)
        self.assertEqual(self.conntrack_calls(), [mappings, delete, mappings, zone, mappings, zone])
        self.assertLess(calls.index(('nft','delete','table','inet','xq_proxy')), calls.index(zone))
        self.assertEqual(self.kernel.zone_entries, [])
        self.assertEqual(self.resolver_identity(), before)
        state = self.load_state()
        self.assertEqual((state['phase'], state['dns_active'], state['dns_zone'], state['dns_mark']),
                         ('off', False, 20262, DNS_MARK))
        self.assertFalse(self.enabled.exists())
        self.assertFalse(self.runtime.exists())
        self.assertFalse(self.kernel.guard)
        self.assertEqual(self.syslog.records,
                         [(syslog.LOG_INFO, 'off completed: owned DNS mappings, routes and guard removed; '
                                            + CONTROLLER_ID)])

    def test_off_leaves_rewritten_resolver_untouched(self):
        # WSL regenerated resolv.conf as a regular file while ON; it is not ours to restore.
        self.set_resolver(b'# generated by WSL\nnameserver 10.255.255.254\n')
        before = self.resolver_identity()
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.resolver_identity(), before)

    def test_off_without_conntrack_refuses_before_any_change(self):
        self.conntrack.unlink()
        before = self.world()
        with self.assertRaisesRegex(RuntimeError, re.escape(NEED_CONNTRACK)):
            self.capture('off')
        self.assertEqual(self.kernel.calls, [('nft','list','table','inet','xq_proxy')])
        self.assertEqual(self.world(), before)

    def test_off_conntrack_failure_keeps_guard_and_resumes(self):
        for code, stderr in ((2, 'conntrack v1.4.8 (conntrack-tools): Operation failed: invalid parameters'),
                             (1, 'conntrack v1.4.8 (conntrack-tools): Operation not permitted')):
            with self.subTest(code=code, stderr=stderr):
                self.reset()
                self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
                self.kernel.delete_error = (code, stderr + '\n')
                with self.assertRaises(RuntimeError) as caught:
                    self.capture('off')
                # Three deletes that removed nothing, and the count that is left.
                self.assertEqual(str(caught.exception),
                                 '清理本功能 DNS conntrack 失败：删除 3 次后仍有 1 条映射；guard 保留：' + stderr)
                self.assertEqual(self.conntrack_calls().count((str(self.conntrack), *CONNTRACK_DELETE)), 3)
                self.assertTrue(self.kernel.guard)
                self.assertNotIn('dns_nat_output', chains(self.kernel.table))
                # Routes and rules are removed only after the mappings are shown to be gone.
                self.assertFalse([call for call in self.kernel.calls if call[:1] == ('ip',) and 'del' in call])
                self.assertFalse(self.enabled.exists())
                self.assertEqual(self.load_state()['phase'], 'disabling')
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('OFF，但存在残留配置', output)
                self.assertIn('建议执行：xq_proxyoff 清理残留配置', output)
                # A rerun resumes the cleanup once conntrack works.
                self.kernel.delete_error = None
                result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertFalse(self.kernel.guard)
                self.assertEqual(self.load_state()['phase'], 'off')

    def test_dns_mapping_deletes_are_judged_by_listing_again(self):
        delete, mappings = (str(self.conntrack), *CONNTRACK_DELETE), (str(self.conntrack), *CONNTRACK_MAPPINGS)
        # Not ours: a flow in the zone with neither mark nor entry is never deleted.
        other = FOREIGN_FLOW
        def deletes():
            return self.conntrack_calls().count(delete)
        with self.subTest('conntrack before 1.4.8 stops at an entry already gone: deletes repeat'):
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)] * 4 + [other]
            self.kernel.delete_stops = [1, 2]
            result, output = self.capture('off')
            # Complete, but the flow that is not ours keeps the next ON from the zone: status says so,
            # and so does the OFF, which has not failed for it.
            self.assertEqual(result, 0, output)
            self.assertIn('代理状态：OFF，但开启会被拒绝', output)
            self.assertIn('检查异常：' + FOREIGN_IN_ZONE.format(1), output)
            self.assertEqual(output.splitlines()[-1], ZONE_AFTER_OFF)
            self.assertEqual(deletes(), 3)
            self.assertEqual([call for call in self.conntrack_calls() if '-D' in call], [delete] * 3)
            self.assertEqual(self.kernel.zone_entries, [other])
            self.assertFalse(self.kernel.guard)
            self.assertEqual(self.load_state()['phase'], 'off')
            self.assertEqual(self.syslog.records[-1],
                             (syslog.LOG_WARNING, 'off completed: ' + ZONE_KEEPS_ON + CONTROLLER_ID))
        with self.subTest('words of its own and a failing exit status: the listing decides'):
            self.reset()
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)] * 2
            self.kernel.delete_result = (1, 'conntrack v1.4.7 (conntrack-tools): Operation failed: Device or resource busy\n')
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual(self.conntrack_calls()[:3], [mappings, delete, mappings])
            self.assertEqual(deletes(), 1)
        with self.subTest('progress resets the count of deletes that removed nothing'):
            self.reset()
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)] * 3
            self.kernel.delete_stops = [0, 0, 1, 0, 0, 1, 0, 0]
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual(deletes(), 9)
        def many_stopping_early():
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)] * 60
            self.kernel.delete_stops = [1] * 60
        def coming_back():
            # Something else keeps marking flows: each complete delete is followed by a new one.
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
            self.kernel.on_delete = lambda: self.kernel.zone_entries.append(ZONE_ENTRY.format(mark=DNS_MARK))
        for label, prepare, attempts, left, detail in (
                ('a total limit, even while every delete makes progress', many_stopping_early, 50, 10, DELETE_STOPPED),
                ('mappings that keep coming back', coming_back, 3, 1,
                 'conntrack v1.4.8 (conntrack-tools): 1 flow entries have been deleted.')):
            with self.subTest(label):
                self.reset()
                prepare()
                with self.assertRaises(RuntimeError) as caught:
                    self.capture('off')
                # The count that is left, truthfully, and the guard of the shutdown stage stays.
                self.assertEqual(str(caught.exception), f'清理本功能 DNS conntrack 失败：删除 {attempts} 次后仍有 '
                                                        f'{left} 条映射；guard 保留：' + detail)
                self.assertEqual(deletes(), attempts)
                self.assertTrue(self.kernel.guard)
                self.assertNotIn('dns_nat_output', chains(self.kernel.table))
                self.assertFalse([call for call in self.kernel.calls if call[:1] == ('ip',) and 'del' in call])
                self.kernel.on_delete = None
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('代理状态：OFF，但存在残留配置', output)
                self.assertIn(f'检查异常：OFF 状态仍有 {len(self.kernel.zone_entries)} 条本功能 DNS 映射', output)
                # The OFF that is suggested finishes.
                result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertEqual(self.kernel.zone_entries, [])
        with self.subTest('a listing that fails after a delete is no success'):
            self.reset()
            self.kernel.zone_entries = [ZONE_ENTRY.format(mark=DNS_MARK)]
            self.kernel.mapping_list_errors = [None, 'conntrack v1.4.8 (conntrack-tools): Operation not permitted']
            with self.assertRaises(RuntimeError) as caught:
                self.capture('off')
            self.assertEqual(str(caught.exception),
                             '无法列出本功能 DNS conntrack 映射：conntrack v1.4.8 (conntrack-tools): Operation not permitted')
            self.assertTrue(self.kernel.guard)
            self.assertEqual(self.load_state()['phase'], 'disabling')
        with self.subTest('nothing listed, nothing deleted'):
            self.reset()
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual(deletes(), 0)

    def test_boot_off_does_not_stop_own_unit(self):
        result, output = self.capture('off',from_boot=True)
        self.assertEqual(result,0,output)
        self.assertNotIn(('systemctl','stop','xq-proxy-boot.service'),self.kernel.calls)
        self.assertEqual(self.syslog.records[-1],
                         (syslog.LOG_INFO, 'boot-off completed: owned DNS mappings, routes and guard removed; '
                                           + CONTROLLER_ID))

    def test_boot_off_after_terminated_on_session_needs_conntrack(self):
        # wsl --terminate while ON: flag and state persist, kernel state is gone.
        self.kernel.clear()
        self.conntrack.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, re.escape(NEED_CONNTRACK)):
            self.capture('off', from_boot=True)
        self.assertTrue(self.enabled.exists())
        self.conntrack.chmod(0o755)
        result, output = self.capture('off', from_boot=True)
        self.assertEqual(result, 0, output)
        # The mappings are listed (a new boot has none, so nothing is deleted), and the zone for
        # anything else of this feature (none either); then the status of the completed OFF lists
        # both again: none.
        self.assertEqual(self.conntrack_calls(),
                         [(str(self.conntrack), *CONNTRACK_MAPPINGS), (str(self.conntrack), *ZONE_LIST)] * 2)
        self.assertEqual(self.kernel.loads, [])
        self.assertFalse(self.enabled.exists())
        self.assertEqual(self.load_state()['phase'], 'off')

    def test_completion_events_name_the_controller_by_its_own_file(self):
        # What the upgrade guide tells to look for after a restart of the distribution: the first
        # 12 hex digits of the sha256 of the controller file that ran.
        own = 'controller ' + sha256(CONTROLLER.read_bytes())[:12]
        result, output = self.capture('off', from_boot=True)
        self.assertEqual(result, 0, output)
        self.assertEqual(self.syslog.records[-1],
                         (syslog.LOG_INFO, 'boot-off completed: owned DNS mappings, routes and guard removed; ' + own))
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.syslog.records[-1],
                         (syslog.LOG_INFO, 'on completed: configuration and default DNS healthy; ' + own))
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.syslog.records[-1],
                         (syslog.LOG_INFO, 'off completed: owned DNS mappings, routes and guard removed; ' + own))
        # Read from its file when the event is written: another file, another name; none, unknown.
        other = self.root/'another-revision'
        other.write_bytes(CONTROLLER.read_bytes() + b'# another revision\n')
        self.g['__file__'] = str(other)
        self.assertEqual(self.g['controller_identity'](), 'controller ' + sha256(other.read_bytes())[:12])
        other.unlink()
        self.assertEqual(self.g['controller_identity'](), 'controller unknown')

    def test_off_leaves_the_boot_unit_alone(self):
        # Stopped, xq-proxy-boot.service would be started again by the next start of
        # multi-user.target (isolate, systemctl default), in the middle of whatever ON is up then.
        for from_boot in (False, True):
            with self.subTest(boot=from_boot):
                self.reset()
                result, output = self.capture('off', from_boot=from_boot)
                self.assertEqual(result, 0, output)
                self.assertEqual([call for call in self.kernel.calls if 'xq-proxy-boot.service' in call], [])

    def boot_off_as_systemd(self):
        """xq-proxy-boot.service's ExecStart: the real main() and __main__ block, as root."""
        self.g['os'] = Euid(0)
        return self.run_entry(None, argv=['xq-proxyctl', 'boot-off'])

    def test_boot_off_resets_the_switch_only_while_the_system_starts(self):
        done = (syslog.LOG_INFO, 'boot-off completed: owned DNS mappings, routes and guard removed; ' + CONTROLLER_ID)
        for state in ('initializing', 'starting'):
            with self.subTest(state):
                self.reset()
                self.kernel.system_state = state
                code, out, err = self.boot_off_as_systemd()
                self.assertEqual((code, err), (0, ''))
                self.assertIn('代理状态：已关闭（恢复原网络）', out)
                self.assertIn(SYSTEM_STATE, self.kernel.calls)
                self.assertFalse(self.enabled.exists())
                self.assertFalse(self.kernel.guard)
                self.assertEqual(self.syslog.records[-1], done)
        # Started again later (a start of multi-user.target after the unit was stopped, or by hand):
        # the switch is someone's choice by now. Nothing changes; the failure names the way to OFF.
        for state in ('running', 'degraded', 'maintenance', 'stopping'):
            with self.subTest(state):
                self.reset()
                self.kernel.system_state = state
                with contextlib.redirect_stdout(io.StringIO()):
                    self.as_root('status')      # the control lock as any command before leaves it
                self.kernel.calls.clear()
                before = self.world()
                code, out, err = self.boot_off_as_systemd()
                refused = (f'xq-proxy-boot.service 只在系统启动过程中把代理复位为 OFF；现在 systemd 的 SystemState 是 {state}，'
                           '不在启动过程中，没有改动任何配置。要关闭代理请执行 xq_proxyoff')
                self.assertEqual((code, out), (1, ''))
                self.assertEqual(err, 'xq-proxy: ' + refused + '\n未自动回退直连。恢复原网络请执行 sudo xq-proxyctl off。\n')
                self.assertEqual(self.world(), before)
                self.assertEqual(self.mutations(), [])
                self.assertEqual(self.syslog.records[-2:], [
                    (syslog.LOG_WARNING, f'boot-off refused: systemd SystemState is {state}, not starting up; nothing changed'),
                    (syslog.LOG_ERR, 'controller failed: ' + refused)])
                self.assertTrue(self.enabled.exists())
                self.assertTrue(self.kernel.core)
        # What cannot be read keeps nothing from a reset: OFF is what a start is to give. Nor does a
        # systemctl that gives no answer in time (run() raises), or that cannot be run at all.
        for label, unread in (
                ('systemctl fails', (1, 'Failed to connect to bus: No such file or directory')),
                ('systemctl does not answer in time', subprocess.TimeoutExpired(given(SYSTEM_STATE), 35)),
                ('no systemctl to run', FileNotFoundError(errno.ENOENT, 'No such file or directory', '/usr/bin/systemctl'))):
            with self.subTest('SystemState cannot be read: ' + label):
                self.reset()
                self.kernel.system_state = unread
                code, out, err = self.boot_off_as_systemd()
                self.assertEqual((code, err), (0, ''))
                self.assertIn('代理状态：已关闭（恢复原网络）', out)
                self.assertFalse(self.enabled.exists())
                self.assertFalse(self.kernel.guard)
                self.assertIn((syslog.LOG_WARNING, 'boot-off: systemd SystemState cannot be read; resetting to OFF as at a start'),
                              self.syslog.records)
                self.assertEqual(self.syslog.records[-1], done)
                self.assertEqual(self.g['system_state'](), None)

    def test_boot_off_after_clean_off_does_not_need_conntrack(self):
        self.make_off()
        self.conntrack.unlink()
        result, output = self.capture('off', from_boot=True)
        self.assertEqual(result, 0, output)
        self.assertEqual(self.conntrack_calls(), [])

    def test_off_and_boot_off_on_a_kernel_booted_without_ipv6(self):
        # ipv6.disable=1: no IPv6 sysctls at all, and ip cannot list an IPv6 rule or route.
        self.make_off()
        shutil.rmtree(self.sysctl/'ipv6')
        self.kernel.no_ipv6 = True
        for from_boot in (True, False):
            with self.subTest(boot=from_boot):
                self.kernel.calls.clear()
                result, output = self.capture('off', from_boot=from_boot)
                self.assertEqual(result, 0, output)
                self.assertIn('代理状态：已关闭（恢复原网络）', output)
                self.assertFalse([call for call in self.kernel.calls if call[:1] == ('ip',) and '-6' in call])
        # ON still refuses there before its first change, as it always has.
        self.kernel.calls.clear()
        self.syslog.records.clear()
        self.assert_clean_on_refused('/usr/sbin/ip -N -j -6 rule show: RTNETLINK answers: Address family not supported by protocol')

    # OFF removes this feature's own rules and routes only, and shows each one gone.

    def test_off_removes_only_its_own_rules_and_routes(self):
        local = {'priority': 0, 'src': 'all', 'table': 'local'}
        # Someone else's: extra selectors at our priorities, another UID, IPv6 priorities we never use,
        # and routes in our table that are not ours.
        foreign4 = [{'priority': 18402, 'src': '192.0.2.0/24', 'table': '20260'},
                    {'priority': 18401, 'src': 'all', 'uid_start': 1000, 'uid_end': 1000, 'table': 'main'}]
        foreign6 = [{'priority': 18400, 'src': 'all', 'iif': 'xq-tun', 'table': 'main'},
                    {'priority': 18401, 'src': 'all', 'uid_start': 999, 'uid_end': 999, 'table': 'main'}]
        foreign_routes = [{'dst': 'default', 'dev': 'eth9', 'metric': 5, 'flags': []},
                          {'type': 'blackhole', 'dst': 'default', 'metric': 7, 'flags': []}]
        self.kernel.rules4 += copy.deepcopy(foreign4)
        self.kernel.rules6 += copy.deepcopy(foreign6)
        self.kernel.routes4 += copy.deepcopy(foreign_routes)
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertIn('代理状态：已关闭（恢复原网络）', output)
        self.assertEqual(self.kernel.rules4, [local] + foreign4)
        self.assertEqual(self.kernel.rules6, [local] + foreign6)
        self.assertEqual(sorted(self.kernel.routes4, key=str), sorted(foreign_routes, key=str))
        self.assertEqual(self.kernel.routes6, [])
        # Each delete names exactly the object of ours it removes (the TUN route left with the core).
        self.assertEqual([call for call in self.kernel.calls if call[:1] == ('ip',) and 'del' in call], [
            ('ip','-4','rule','del','pref','18400','iif','xq-tun','lookup','main'),
            ('ip','-4','rule','del','pref','18401','uidrange','999-999','lookup','main'),
            ('ip','-4','rule','del','pref','18402','lookup','20260'),
            ('ip','-4','route','del','blackhole','default','metric','32760','table','20260'),
            ('ip','-6','rule','del','pref','18402','lookup','20260'),
            ('ip','-6','route','del','unreachable','default','metric','1024','table','20260')])
        # A repeated OFF finds nothing of ours: no rule, route or ruleset change.
        self.kernel.calls.clear()
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertEqual([call for call in self.mutations() if call[0] in ('ip', 'nft')], [])
        # What is left is someone else's: no residue, but a first ON refuses over it as before.
        self.kernel.calls.clear()
        self.syslog.records.clear()
        self.assert_clean_on_refused('Reserved policy routing priority is already in use')

    def test_off_past_a_foreign_rule_of_the_same_priority(self):
        # Someone else's rule ahead of ours at 18402. The kernel deletes the first rule that a
        # selector matches and takes what it leaves out as a wildcard.
        ours = {'priority': 18402, 'src': 'all', 'table': '20260'}
        other_table = {'priority': 18402, 'src': '192.0.2.0', 'srclen': 24, 'table': 'main'}
        # ip rule add refuses one with only a source prefix more as already there; one with an iif it adds.
        same_table = {'priority': 18402, 'src': 'all', 'iif': 'eth0', 'table': '20260'}
        with self.subTest('their selector differs: ours is deleted past it'):
            self.kernel.rules4.remove(ours)
            self.kernel.rules4[1:1] = [dict(other_table)]
            self.kernel.rules4.append(dict(ours))
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertEqual([r for r in self.kernel.rules4 if r['priority'] == 18402], [other_table])
        with self.subTest('ours would match theirs first: ours stays, theirs too, and OFF says why'):
            self.reset()
            self.kernel.rules4.remove(ours)
            self.kernel.rules4[1:1] = [dict(same_table)]
            self.kernel.rules4.append(dict(ours))
            with self.assertRaises(RuntimeError) as caught:
                self.capture('off')
            self.assertEqual(str(caught.exception),
                             '本功能的 -4 策略路由删除失败；guard 保留：优先级 18402 上排在本功能规则之前的另一条规则'
                             '也符合它的删除条件，删除会先删掉那一条；请先移走那条规则')
            self.assertEqual([r for r in self.kernel.rules4 if r['priority'] == 18402], [same_table, ours])
            self.assertNotIn(('ip','-4','rule','del','pref','18402','lookup','20260'), self.kernel.calls)
            self.assertTrue(self.kernel.guard)
            # Theirs moved away, the repeated OFF finishes.
            self.kernel.rules4.remove(same_table)
            result, output = self.capture('off')
            self.assertEqual(result, 0, output)
            self.assertFalse([r for r in self.kernel.rules4 if r['priority'] == 18402])

    def test_a_failed_delete_is_reported_and_a_repeated_off_finishes(self):
        error = 'RTNETLINK answers: Operation not permitted'
        for kind, attribute, said, residue in (
                # Every delete fails: all three IPv4 rules stay.
                ('rule', 'rule_delete_error', '本功能的 -4 策略路由删除失败；guard 保留：',
                 '检查异常：OFF 状态仍有 3 条 -4 策略路由残留'),
                ('route', 'route_delete_error', '路由表 20260 中本功能的 -4 路由删除失败；guard 保留：',
                 '检查异常：OFF 状态仍有路由表 20260 的 1 条 -4 路由残留')):
            with self.subTest(kind):
                self.reset()
                setattr(self.kernel, attribute, (2, error))
                with self.assertRaises(RuntimeError) as caught:
                    self.capture('off')
                self.assertEqual(str(caught.exception), said + error)
                # Still the shutdown-stage guard: nothing goes out direct while the route stays.
                self.assertTrue(self.kernel.guard)
                self.assertNotIn('dns_nat_output', chains(self.kernel.table))
                self.assertEqual(self.load_state()['phase'], 'disabling')
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('OFF，但存在残留配置', output)
                self.assertIn(residue, output)
                setattr(self.kernel, attribute, None)
                result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertFalse(self.kernel.guard)
                self.assertEqual((self.kernel.routes4, self.kernel.routes6), ([], []))

    def test_route_cleanup_where_the_table_never_existed_changes_nothing(self):
        self.make_off()
        self.kernel.calls.clear()
        for _ in range(2):
            self.g['remove_routes'](self.load_state())
        self.assertEqual(self.mutations(), [])
        # Only listings: of the rules, and a dump of all tables instead of asking for a missing one.
        self.assertEqual(set(self.kernel.calls), {('ip','-N','-j','-4','rule','show'), ('ip','-N','-j','-6','rule','show'),
                                                  ('ip','-N','-j','-4','route','show','table','all'),
                                                  ('ip','-N','-j','-6','route','show','table','all')})

    def test_off_recognises_its_rules_by_shape_when_the_state_file_is_lost(self):
        self.statefile.unlink()
        result, output = self.capture('off')
        self.assertEqual(result, 0, output)
        self.assertFalse([rule for rule in self.kernel.rules4 + self.kernel.rules6
                          if rule.get('priority') in (18400, 18401, 18402)])
        self.assertEqual((self.kernel.routes4, self.kernel.routes6), ([], []))

    def test_off_status_reports_leftover_routes_and_dns_mappings(self):
        cases = (('blackhole', lambda: self.kernel.routes4.append(dict(BLACKHOLE_ROUTE)),
                  '检查异常：OFF 状态仍有路由表 20260 的 1 条 -4 路由残留'),
                 ('IPv6 unreachable', lambda: self.kernel.routes6.append(dict(UNREACHABLE_ROUTE)),
                  '检查异常：OFF 状态仍有路由表 20260 的 1 条 -6 路由残留'),
                 ('DNS mappings', lambda: self.kernel.zone_entries.extend([ZONE_ENTRY.format(mark=DNS_MARK)] * 2),
                  '检查异常：OFF 状态仍有 2 条本功能 DNS 映射'))
        for label, leave, said in cases:
            with self.subTest(label):
                self.reset()
                self.make_off()
                leave()
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('代理状态：OFF，但存在残留配置', output)
                self.assertIn(said, output)
                self.assertIn('建议执行：xq_proxyoff 清理残留配置', output)
                # That suggestion holds: OFF removes it, and then nothing is left.
                result, output = self.capture('off')
                self.assertEqual(result, 0, output)
                self.assertNotIn('检查异常', output)
        with self.subTest('mappings that cannot be listed are reported, not taken for none'):
            self.reset()
            self.make_off()
            self.kernel.zone_list_error = 'conntrack v1.4.8 (conntrack-tools): Operation not permitted'
            result, output = self.capture('status')
            self.assertEqual(result, 1)
            self.assertIn('检查异常：无法列出本功能 DNS conntrack 映射：conntrack v1.4.8 (conntrack-tools): '
                          'Operation not permitted', output)
        with self.subTest("someone else's route in table 20260 is no residue"):
            self.reset()
            self.make_off()
            self.kernel.routes4.append({'dst': 'default', 'dev': 'eth9', 'flags': []})
            result, output = self.capture('status')
            self.assertEqual(result, 0, output)

    # Resolver baseline: only a real migration of the legacy TUN resolver depends on it.

    def obsolete_cases(self):
        return (('WSL no longer generates its resolver', None, None),
                ('both written by the old controller', self.file_snapshot(self.managed), self.managed),
                ('malformed baseline, WSL file without nameserver', {'kind': 'lost'}, b'# no DNS servers\n'))

    def unrecoverable_legacy_resolver(self):
        """resolv.conf still is the old TUN resolver and nothing verifiable can replace it."""
        self.set_resolver(self.managed)
        self.patch_state(resolver_before=self.file_snapshot(self.managed))
        self.wsl.write_bytes(self.managed)

    def test_off_and_boot_off_ignore_obsolete_baseline_of_unmanaged_resolver(self):
        for label, baseline, fallback in self.obsolete_cases():
            for from_boot in (False, True):
                with self.subTest(label, boot=from_boot):
                    self.reset()
                    self.obsolete_baseline(baseline, fallback)
                    before = self.resolver_identity()
                    result, output = self.capture('off', from_boot=from_boot)
                    self.assertEqual(result, 0, output)
                    self.assertIn('代理状态：已关闭（恢复原网络）', output)
                    # The resolver in use was not ours to restore and is left alone.
                    self.assertEqual(self.resolver_identity(), before)
                    self.assertFalse(self.kernel.guard)
                    self.assertFalse(self.kernel.core)
                    self.assertFalse(self.enabled.exists())
                    self.assertEqual(self.load_state()['phase'], 'off')

    def test_boot_off_after_terminated_on_session_ignores_obsolete_baseline(self):
        # wsl --terminate while ON: flag and state persist, kernel state is gone.
        self.obsolete_baseline()
        self.kernel.clear()
        before = self.resolver_identity()
        result, output = self.capture('off', from_boot=True)
        self.assertEqual(result, 0, output)
        self.assertEqual(self.resolver_identity(), before)
        self.assertFalse(self.enabled.exists())
        self.assertEqual(self.load_state()['phase'], 'off')
        self.assertEqual(self.syslog.records[-1],
                         (syslog.LOG_INFO, 'boot-off completed: owned DNS mappings, routes and guard removed; '
                                           + CONTROLLER_ID))

    def test_repeated_on_ignores_obsolete_baseline_of_unmanaged_resolver(self):
        for label, baseline, fallback in self.obsolete_cases():
            with self.subTest(label):
                self.reset()
                self.obsolete_baseline(baseline, fallback)
                before = self.resolver_identity()
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertNotIn('检查异常', output)
                self.assertEqual(self.resolver_identity(), before)
                self.assertTrue(self.kernel.guard)
                self.assertNotIn(('systemctl','restart','xq-proxy.service'), self.kernel.calls)
                # The dead baseline is replaced by the resolver actually in use.
                saved = self.load_state()['resolver_before']
                self.assertEqual(saved, self.g['resolver_snapshot']())
                self.assertTrue(self.g['safe_snapshot'](saved))

    def test_repeated_on_repairs_baseline_from_verified_wsl_file_as_before(self):
        # Unchanged order of preference: a usable saved baseline, else WSL's verified file.
        self.set_resolver(b'# regenerated as a regular file\nnameserver 10.255.255.254\n')
        self.patch_state(resolver_before={'kind': 'lost'})
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual(self.load_state()['resolver_before'], self.good)
        self.assertFalse(self.resolv.is_symlink())

    def test_repeated_on_leaves_baseline_alone_when_nothing_usable_exists(self):
        # No baseline, no WSL file and a resolver that links to nothing: glibc asks its
        # default, which is taken over, and the ON itself is not held hostage by the baseline.
        self.patch_state(resolver_before={'kind': 'lost'})
        self.resolv.unlink()
        self.resolv.symlink_to(self.root/'wsl'/'missing.conf')
        self.wsl.unlink()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assertEqual([line for line in output.splitlines() if line.startswith(('检查异常：', '提示：'))],
                         ['提示：' + GLIBC_DEFAULT_NOTE.format(self.resolv)])
        self.assertTrue(self.kernel.guard)
        self.assertTrue(self.enabled.exists())
        self.assertEqual(self.load_state()['resolver_before'], {'kind': 'lost'})

    def test_first_on_ignores_obsolete_baseline_of_unmanaged_resolver(self):
        for label, baseline, fallback in self.obsolete_cases():
            with self.subTest(label):
                self.reset()
                self.make_off()
                self.obsolete_baseline(baseline, fallback)
                before = self.resolver_identity()
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertEqual(self.resolver_identity(), before)
                self.assertEqual(self.load_state()['resolver_before'], self.g['resolver_snapshot']())

    def test_legacy_resolver_without_safe_baseline_is_never_replaced(self):
        with self.subTest('repeated ON keeps the guard it re-applied first'):
            self.unrecoverable_legacy_resolver()
            with self.assertRaisesRegex(RuntimeError, re.escape(BAD_BASELINE)):
                self.capture('on')
            self.assertEqual(self.resolv.read_bytes(), self.managed)
            self.assertEqual(self.mutations(), [('nft','-f','-')])
            self.assertIn('dns_nat_output', chains(self.kernel.table))
            self.assertTrue(self.enabled.exists())
            self.assertTrue(self.kernel.core)
            self.assertEqual(self.kernel.handshakes, [])
        for from_boot in (False, True):
            with self.subTest('OFF refuses before any change', boot=from_boot):
                self.reset()
                self.unrecoverable_legacy_resolver()
                before = self.world()
                with self.assertRaisesRegex(RuntimeError, re.escape(BAD_BASELINE)):
                    self.capture('off', from_boot=from_boot)
                self.assertEqual(self.world(), before)
                self.assertEqual(self.mutations(), [])
                self.assertEqual(self.syslog.records, [])

    def test_legacy_resolver_migrates_through_verified_wsl_fallback(self):
        # The saved baseline is unusable, but WSL's own file can be verified: migration still works.
        for label, action, arguments in (('repeated ON', 'on', {}), ('OFF', 'off', {}),
                                         ('boot-off', 'off', {'from_boot': True})):
            with self.subTest(label):
                self.reset()
                self.set_resolver(self.managed)
                self.patch_state(resolver_before=self.file_snapshot(self.managed))
                result, output = self.capture(action, **arguments)
                self.assertEqual(result, 0, output)
                self.assertEqual(os.readlink(self.resolv), str(self.wsl))
                self.assertEqual(self.load_state()['resolver_before'], self.good)
                self.assertEqual(self.enabled.exists(), action == 'on')

    # status.

    def test_healthy_status_returns_zero_without_mutation(self):
        before = (self.resolver_identity(), self.statefile.read_bytes())
        result, output = self.capture('status')
        self.assertEqual(result,0,output)
        self.assertIn('代理状态：已开启（WSL 全流量）',output)
        self.assertIn(DNS_TAKEOVER,output)
        self.assertIn(CHECK_OK,output)
        self.assertIn('默认 DNS 连通性：'+PROBE_OK[1],output)
        self.assertNotIn('检查异常',output)
        self.assertEqual(self.probes,[4])
        self.assertFalse(any('stop' in call or 'restart' in call or 'delete' in call or '-D' in call
                             for call in self.kernel.calls))
        self.assertEqual(self.kernel.loads,[])
        self.assertEqual((self.resolver_identity(), self.statefile.read_bytes()),before)
        self.assertEqual(self.syslog.records,[])

    def test_status_reports_baseline_only_with_legacy_resolver(self):
        def issues(output):
            return [line for line in output.splitlines() if line.startswith('检查异常：')]
        for label, baseline, fallback in self.obsolete_cases():
            with self.subTest('ON, unmanaged resolver', baseline=label):
                self.reset()
                self.obsolete_baseline(baseline, fallback)
                result, output = self.capture('status')
                self.assertEqual(result, 0, output)
                self.assertEqual(issues(output), [])
                self.assertIn(CHECK_OK, output)
                self.assertEqual(self.probes, [4])
        legacy = '检查异常：仍残留旧版 TUN resolver；需要迁移回原 DNS'
        for label, baseline, expected in (('unusable', self.file_snapshot(self.managed), [legacy, '检查异常：原 DNS 恢复备份不可用']),
                                          ('usable', self.good, [legacy])):
            with self.subTest('ON, legacy resolver', baseline=label):
                self.reset()
                self.set_resolver(self.managed)
                self.patch_state(resolver_before=baseline)
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                self.assertIn('代理状态：ON，但配置异常', output)
                self.assertEqual(issues(output), expected)
                self.assertIn(NOT_PROBED, output)
        with self.subTest('OFF, unmanaged resolver, obsolete baseline'):
            self.reset()
            self.make_off()
            self.obsolete_baseline()
            result, output = self.capture('status')
            self.assertEqual(result, 0, output)
            self.assertIn('代理状态：已关闭（恢复原网络）', output)
            self.assertEqual(issues(output), [])

    def test_flushed_ruleset_is_reported_and_repeated_on_restores_guard_first(self):
        # "nft flush ruleset" (or nftables.service loading a file that flushes) removed inet xq_proxy while ON.
        self.kernel.guard, self.kernel.table = False, ''
        result, output = self.capture('status')
        self.assertEqual(result, 1)
        self.assertIn('代理状态：ON，但配置异常', output)
        self.assertIn('防直连：缺失', output)
        self.assertEqual([line for line in output.splitlines() if line.startswith('检查异常：')],
                         ['检查异常：防直连规则表缺失'])
        self.assertIn('建议执行：xq_proxyon 重新应用配置，或 xq_proxyoff 恢复普通网络', output)
        self.assertIn(NOT_PROBED, output)
        # status only reports; the table stays missing until ON or OFF is run.
        self.assertEqual(self.mutations(), [])
        self.assertFalse(self.kernel.guard)
        self.kernel.calls.clear()
        pid = self.kernel.main_pid
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        # Re-loading the guard is all ON changes. Its first change is the block-only guard,
        # before the checks that may refuse, the gateway lookup and Karing; then the full one.
        calls = self.kernel.calls
        self.assertEqual(self.mutations(), [('nft','-f','-')] * 3)
        self.assertEqual(self.kernel.loads[0], self.g['guard_text'](self.state, dns_active=False))
        first = calls.index(('nft','-f','-'))
        for later in (('nft','-j','list','ruleset'), SS_ENTRY,
                      ('ip','-j','-4','route','show','table','main','default')):
            self.assertLess(first, calls.index(later))
        self.assertLess(first, self.handshake_index())
        self.assertIn('dns_nat_output', chains(self.kernel.table))
        self.assertEqual(self.load_state()['guard_digest'], sha256(self.kernel.table))
        # The running core is kept, and this ON is complete again.
        self.assertEqual(self.kernel.main_pid, pid)
        self.assertEqual(self.load_state()['phase'], 'active')
        self.assertIn((syslog.LOG_WARNING, 'guard missing while ON: block-only guard loaded before the checks'),
                      self.syslog.records)

    def test_wsl_rewritten_resolver_is_not_flagged(self):
        # WSL may regenerate or relink resolv.conf while ON (the 2026-11-14 outage).
        # Interception is in nft, so none of these is a configuration issue.
        other = self.root/'wsl'/'other.conf'
        other.write_text('nameserver 172.21.32.1\n')
        def relink():
            self.resolv.unlink()
            self.resolv.symlink_to(other)
        cases = (('formerly "wrong DNS" fixture', lambda: self.set_resolver(b'nameserver 172.30.255.20\n')),
                 ('regenerated as a regular file', lambda: self.set_resolver(self.wsl.read_bytes())),
                 ('relinked elsewhere', relink),
                 ('IPv6 entry beside IPv4', lambda: self.set_resolver(b'nameserver fd00::53\nnameserver 9.9.9.9\n')))
        for label, change in cases:
            with self.subTest(label):
                change()
                self.probes.clear()
                result, output = self.capture('status')
                self.assertEqual(result, 0, output)
                self.assertNotIn('检查异常', output)
                self.assertIn(CHECK_OK, output)
                self.assertEqual(self.probes, [4])

    def test_resolver_without_usable_ipv4_dns_returns_nonzero(self):
        cases = ((b'nameserver fd00::53\n', '默认 resolver 缺少 IPv4 DNS（IPv6 仍按策略阻断）'),
                 (b'nameserver fd00::1\nnameserver fd00::2\nnameserver ::1\nnameserver 9.9.9.9\n', FOURTH_ONLY))
        for data, issue in cases:
            with self.subTest(data=data):
                self.set_resolver(data)
                result, output = self.capture('status')
                self.assertEqual(result,1)
                self.assertIn('ON，但配置异常',output)
                self.assertIn('检查异常：'+issue,output)
                self.assertIn(NOT_PROBED,output)
                self.assertEqual(self.probes,[])

    def test_resolver_is_read_as_glibc_reads_it(self):
        # (resolv.conf, the servers glibc asks, those it never asks, rotate), as glibc 2.39 reads it.
        default = ['127.0.0.1']
        cases = (
            (b'nameserver 9.9.9.9\n', ['9.9.9.9'], [], False),
            (b'nameserver\t9.9.9.9\t# the resolver\n', ['9.9.9.9'], [], False),
            (b'nameserver 9.9.9.9 1.1.1.1\n', ['9.9.9.9'], [], False),             # the first word alone
            (b' nameserver 9.9.9.9\n\tnameserver 1.1.1.1\n', default, [], False),  # not at the start
            (b'#nameserver 1.1.1.1\n;nameserver 1.0.0.1\n', default, [], False),
            (b'NAMESERVER 9.9.9.9\nnameservers 1.1.1.1\nnameserver\n', default, [], False),
            (b'nameserver 9.9.9.9\r\n', default, [], False),                       # CRLF: the CR spoils it
            (b'nameserver 9.9.9.9#x\nnameserver 300.1.1.1\nnameserver not-an-ip\n', default, [], False),
            (b'nameserver 9.9.9.9\x00 junk\nname\x00server 1.1.1.1\n', ['9.9.9.9'], [], False),  # NUL ends a line
            (b'nameserver 9.9.9.9\xff\n', default, [], False),
            (b'nameserver 127.1\nnameserver 0x7f.0.0.2\n', ['127.0.0.1', '127.0.0.2'], [], False),
            (b'nameserver fe80::1%eth0\nnameserver ::ffff:9.9.9.9\n', ['fe80::1%eth0', '::ffff:9.9.9.9'], [], False),
            (b'nameserver 1.1.1.1\nnameserver 1.0.0.1\nnameserver 8.8.8.8\nnameserver 9.9.9.9\n',
             ['1.1.1.1', '1.0.0.1', '8.8.8.8'], ['9.9.9.9'], False),
            (b'options timeout:1 rotate\nnameserver 9.9.9.9\n', ['9.9.9.9'], [], True),
            (b'options\trotatex\n', default, [], True),                              # options by their prefix
            (b'# options rotate\noptions edns0\n', default, [], False),
            (b'', default, [], False),
        )
        for data, used, unused, rotate in cases:
            with self.subTest(data=data):
                asked, never, rotates = self.g['glibc_servers'](data)
                self.assertEqual(([self.g['shown'](entry) for entry in asked], [self.g['shown'](entry) for entry in never],
                                  rotates), (used, unused, rotate))
        # Under ON every IPv4 server, an IPv4-mapped one and glibc's default included, is taken over.
        taken_over = self.g['taken_over']
        self.assertEqual([str(taken_over(address)) for address, _ in self.g['glibc_servers'](
            b'nameserver ::ffff:9.9.9.9\nnameserver fd00::53\n')[0]], ['9.9.9.9', 'None'])

    def test_resolver_issues_and_notes_follow_glibc(self):
        self.patch_state(phase='active')
        before = '被阻断的 {} 排在 IPv4 nameserver 之前：glibc 每次解析先在它上面失败一次，再问下一个'
        cases = (
            (b'nameserver 10.255.255.254\n', [], []),
            (b'nameserver 9.9.9.9\nnameserver fd00::53\n', [], []),     # asked only when the first fails
            (b'nameserver fd00::53\nnameserver fe80::1%eth0\nnameserver 9.9.9.9\n', [],
             [before.format('fd00::53、fe80::1%eth0')]),
            (b'options rotate\nnameserver 9.9.9.9\nnameserver fd00::53\n', [],
             [f'{self.resolv} 启用了 rotate：被阻断的 fd00::53 会轮流排在首位，这些解析先在它上面失败一次，再问下一个']),
            (b'nameserver 9.9.9.9\nnameserver 1.1.1.1\nnameserver 8.8.8.8\nnameserver 1.0.0.1\nnameserver ::1\n', [],
             ['glibc 只使用前 3 个 nameserver，不会查询 1.0.0.1、::1']),
            (b'search example.test\n', [], [GLIBC_DEFAULT_NOTE.format(self.resolv)]),
            (b'nameserver fd00::53\n', ['默认 resolver 缺少 IPv4 DNS（IPv6 仍按策略阻断）'], []),
            (b'nameserver fd00::1\nnameserver fd00::2\nnameserver fd00::3\nnameserver 9.9.9.9\n', [FOURTH_ONLY], []),
        )
        for data, issues, notes in cases:
            with self.subTest(data=data):
                self.set_resolver(data)
                self.assertEqual((self.g['resolver_issues'](), self.g['resolver_notes']()), (issues, notes))
                result, output = self.capture('status')
                self.assertEqual(result, 1 if issues else 0, output)
                self.assertEqual([line for line in output.splitlines() if line.startswith('提示：')],
                                 ['提示：' + note for note in notes])
        # What glibc cannot open counts as empty: its default, which ON takes over.
        for label, change in (('no resolv.conf', lambda: self.resolv.unlink()),
                              ('a directory', lambda: (self.resolv.unlink(), self.resolv.mkdir())),
                              ('a link to nothing', lambda: (self.resolv.unlink(),
                                                             self.resolv.symlink_to(self.root/'missing.conf')))):
            with self.subTest(label):
                self.reset()
                change()
                self.assertEqual((self.g['resolver_issues'](), self.g['resolver_notes']()),
                                 ([], [GLIBC_DEFAULT_NOTE.format(self.resolv)]))
        # Any other read error is one.
        def unreadable():
            raise OSError(errno.EIO, 'Input/output error')
        self.g['RESOLV'] = SimpleNamespace(read_bytes=unreadable)
        self.assertEqual((self.g['resolver_issues'](), self.g['resolver_notes']()), (['DNS 配置不可读取'], []))

    def test_first_on_takes_over_glibcs_default_resolver(self):
        # No nameserver glibc accepts (or no resolv.conf): glibc asks 127.0.0.1, translated like any other.
        for label, change in (('no nameserver', lambda: self.set_resolver(b'# no DNS servers\nsearch example.test\n')),
                              ('unparsable nameserver', lambda: self.set_resolver(b'nameserver not-an-ip\n')),
                              ('CRLF file', lambda: self.set_resolver(b'nameserver 9.9.9.9\r\n')),
                              ('no resolv.conf', lambda: self.resolv.unlink())):
            with self.subTest(label):
                self.reset()
                self.make_off()
                change()
                before = self.resolver_identity()
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)
                self.assertIn('提示：' + GLIBC_DEFAULT_NOTE.format(self.resolv), output)
                self.assertEqual(self.resolver_identity(), before)
        result, network = self.real_probe(b'search example.test\n', {'127.0.0.1': dns_answer()})
        self.assertEqual(result, (True, '成功（默认 DNS 127.0.0.1，example.com A）'))
        self.assertEqual([server for server, _ in network.sent], [('127.0.0.1', 53)])

    def test_legacy_tun_resolver_status_returns_nonzero(self):
        for data in (b'nameserver 172.30.255.2\nnameserver 9.9.9.9\n', self.managed,
                     (self.g['DNS_HEADER']+'\nnameserver 9.9.9.9\n').encode()):
            with self.subTest(data=data):
                self.set_resolver(data)
                result, output = self.capture('status')
                self.assertEqual(result,1)
                self.assertIn('检查异常：仍残留旧版 TUN resolver；需要迁移回原 DNS',output)

    def test_dns_takeover_drift_is_reported(self):
        def edit_guard():
            self.kernel.table += '# edited by hand\n'
        cases = (
            ('guard edited by hand', edit_guard, 'DNS 接管或防直连规则与已安装摘要不匹配'),
            # The block-only form on record while ON: an ON that put it back has not completed.
            ('guard left in OFF shutdown shape', lambda: self.record_blocking_guard(phase='active'),
             PENDING + BLOCKING + '。请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭'),
            ('UDP listener missing', lambda: self.kernel.listening.update({'-u': False}), '本地 DNS TCP/UDP 40 监听不完整'),
            ('TCP listener missing', lambda: self.kernel.listening.update({'-t': False}), '本地 DNS TCP/UDP 40 监听不完整'),
            ('listener not on loopback', lambda: setattr(self.kernel, 'dns_bind', '0.0.0.0:40'),
             '本地 DNS TCP/UDP 40 监听不完整'),
            ('conntrack removed', lambda: self.conntrack.unlink(), '缺少 conntrack，无法安全关闭 DNS 接管'),
            ('core config drifted', lambda: self.config.write_text('{}\n'), '代理核心配置偏离预期'),
            ('core not reloaded', lambda: self.patch_state(running_config_digest='0'*64), '当前核心尚未加载最新配置'),
            ('core binary replaced', lambda: self.core_binary.write_bytes(b'other\n'), '代理核心二进制已变化，需要重启加载'),
            ('core config missing', lambda: self.config.unlink(), '代理核心配置或二进制不可检查'),
        )
        for label, change, issue in cases:
            with self.subTest(label):
                self.reset()
                change()
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertIn('代理状态：ON，但配置异常', output)
                self.assertIn('配置检查：异常', output)
                self.assertIn('检查异常：' + issue, output)
                self.assertIn('建议执行：xq_proxyon 重新应用配置，或 xq_proxyoff 恢复普通网络', output)
                self.assertIn(NOT_PROBED, output)
                self.assertEqual(self.probes, [])

    def test_failed_default_dns_probe_returns_nonzero(self):
        def broken(timeout=4):
            raise OSError('[Errno 2] No such file or directory')
        timed_out = (False, '10.255.255.254: timed out')
        for label, setup, detail in (('probe timed out', lambda: setattr(self, 'probe_result', timed_out),
                                      '10.255.255.254: timed out'),
                                     ('resolver vanished during the probe', lambda: self.g.update(dns_probe=broken),
                                      '[Errno 2] No such file or directory')):
            with self.subTest(label):
                self.reset()
                setup()
                result, output = self.capture('status')
                self.assertEqual(result, 1)
                # The configuration itself is complete; only the default DNS path failed.
                self.assertIn('代理状态：已开启（WSL 全流量）', output)
                self.assertIn(CHECK_OK, output)
                self.assertIn('默认 DNS 连通性：' + detail, output)
                self.assertIn('配置完整，但默认 DNS 探测失败；请检查上游和服务日志。', output)
                self.assertNotIn('建议执行', output)
                self.assertEqual(self.syslog.records, [(syslog.LOG_WARNING, 'default DNS health probe failed: ' + detail)])

    def test_wrong_rule_uid_and_table_return_nonzero(self):
        cases = ((1,'iif','eth0','TUN 返回路由规则'),
                 (2,'uid_start',1000,'代理用户路由规则'),
                 (2,'uid_end',1000,'代理用户路由规则'),
                 (3,'table','main','IPv4 TUN 路由规则'))
        original = copy.deepcopy(self.kernel.rules4)
        for index,key,value,label in cases:
            with self.subTest(index=index,key=key):
                self.kernel.rules4 = copy.deepcopy(original)
                self.kernel.rules4[index][key] = value
                result, output = self.capture('status')
                self.assertEqual(result,1)
                self.assertIn(label,output)

    def test_wrong_ipv4_default_route_status_returns_nonzero(self):
        self.kernel.routes4 = [{'dst':'default','dev':'eth0'}]
        result, output = self.capture('status')
        self.assertEqual(result,1)
        self.assertIn('IPv4 默认路由',output)

    def test_extra_rule_selectors_are_not_reported_complete(self):
        cases = ({'src':'192.0.2.0/24'}, {'dst':'198.51.100.0/24'},
                 {'fwmark':'0x1'}, {'iif':'eth0'}, {'ipproto':'tcp'})
        original = copy.deepcopy(self.kernel.rules4)
        for extra in cases:
            with self.subTest(extra=extra):
                self.kernel.rules4 = copy.deepcopy(original)
                self.kernel.rules4[3].update(extra)
                result, output = self.capture('status')
                self.assertEqual(result,1)
                self.assertIn('IPv4 TUN 路由规则',output)

    def test_duplicate_policy_rule_is_not_reported_complete(self):
        self.kernel.rules4.append(copy.deepcopy(self.kernel.rules4[3]))
        result, output = self.capture('status')
        self.assertEqual(result,1)
        self.assertIn('IPv4 TUN 路由规则',output)

    def test_changed_gateway_status_returns_nonzero(self):
        self.g['gateway'] = lambda: ('172.22.32.1','eth0')
        result, output = self.capture('status')
        self.assertEqual(result,1)
        self.assertIn('代理上游与当前 Windows 网关或网卡不一致',output)

    def test_unavailable_gateway_status_returns_nonzero(self):
        def unavailable():
            raise RuntimeError('no gateway')
        self.g['gateway'] = unavailable
        result, output = self.capture('status')
        self.assertEqual(result,1)
        self.assertIn('物理默认网关不可用',output)

    def test_missing_ipv6_unreachable_status_returns_nonzero(self):
        self.kernel.routes6 = [{'dst':'default','dev':'eth0','type':'unicast'}]
        result, output = self.capture('status')
        self.assertEqual(result,1)
        self.assertIn('IPv6 不可达路由',output)

    def test_off_with_dns_residue_is_not_reported_clean(self):
        self.make_off()
        self.set_resolver(self.managed)
        result, output = self.capture('status')
        self.assertEqual(result,1)
        self.assertIn('OFF，但存在残留配置',output)
        self.assertIn('检查异常：OFF 状态仍有代理核心、防火墙或 TUN DNS 残留',output)
        self.assertNotIn('DNS 接管',output)
        self.assertEqual(self.probes,[])

    # Default DNS probe (status), against a fake resolver network.

    def test_dns_probe_accepts_matching_answer(self):
        result, network = self.real_probe(b'nameserver 10.255.255.254\n', {'10.255.255.254': dns_answer()})
        self.assertEqual(result, PROBE_OK)
        (server, query), = network.sent
        self.assertEqual(server, ('10.255.255.254', 53))
        # One recursive A query for example.com.
        self.assertEqual(query[2:], struct.pack('!HHHHH', 0x0100, 1, 0, 0, 0)
                         + b'\x07example\x03com\x00\x00\x01\x00\x01')
        self.assertTrue(0 < network.timeouts[0] <= 4)

    def test_dns_probe_rejects_unusable_answers(self):
        cases = {
            'other query ID': (dns_answer(same_id=False), 'DNS 响应 ID/长度不匹配'),
            'short header': (lambda query: query[:2] + b'\x81\x80', 'DNS 响应 ID/长度不匹配'),
            'not a response': (dns_answer(flags=0x0100), 'DNS 响应未返回成功答案'),
            'NXDOMAIN': (dns_answer(flags=0x8183), 'DNS 响应未返回成功答案'),
            'truncated': (dns_answer(flags=0x8380), 'DNS 响应未返回成功答案'),
            'no answer record': (dns_answer(answers=0), 'DNS 响应未返回成功答案'),
            'two questions': (dns_answer(questions=2), 'DNS 响应未返回成功答案'),
            'timeout': (TimeoutError('timed out'), 'timed out'),
            'refused': (ConnectionRefusedError(111, 'Connection refused'), '[Errno 111] Connection refused'),
        }
        for label, (answer, detail) in cases.items():
            with self.subTest(label):
                result, _ = self.real_probe(b'nameserver 10.255.255.254\n', {'10.255.255.254': answer})
                self.assertEqual(result, (False, '10.255.255.254: ' + detail))

    def test_dns_probe_tries_next_ipv4_server_within_budget(self):
        result, network = self.real_probe(b'nameserver fd00::53\nnameserver 10.255.255.254\nnameserver 9.9.9.9\n',
                                          {'10.255.255.254': TimeoutError('timed out'), '9.9.9.9': dns_answer()})
        self.assertEqual(result, (True, '成功（默认 DNS 9.9.9.9，example.com A）'))
        self.assertEqual([server for server, _ in network.sent], [('10.255.255.254', 53), ('9.9.9.9', 53)])
        # The first server gets its share of the 4 s budget, never all of it.
        self.assertTrue(0 < network.timeouts[0] <= 2)
        self.assertTrue(all(0 < value <= 4 for value in network.timeouts))
        result, _ = self.real_probe(b'nameserver 10.255.255.254\nnameserver 9.9.9.9\n',
                                    {'10.255.255.254': TimeoutError('timed out'), '9.9.9.9': dns_answer(flags=0x8182)})
        self.assertEqual(result, (False, '10.255.255.254: timed out; 9.9.9.9: DNS 响应未返回成功答案'))

    def test_dns_probe_sends_nothing_without_ipv4_server_or_time(self):
        result, network = self.real_probe(b'nameserver fd00::53\n', {})
        self.assertEqual(result, (False, '默认 resolver 没有 IPv4 DNS（IPv6 仍按策略阻断）'))
        self.assertEqual(network.sent, [])
        result, network = self.real_probe(b'nameserver 10.255.255.254\n', {'10.255.255.254': dns_answer()}, timeout=0)
        self.assertEqual(result, (False, '默认 DNS 探测超时'))
        self.assertEqual(network.sent, [])

    # Invocation: absolute paths, no inherited directory or environment, isolated interpreters.

    def test_every_command_is_given_by_its_absolute_path(self):
        # The fake kernel refuses a bare name; here, the whole set a cycle uses.
        self.make_off()
        self.kernel.argv.clear()
        for action in ('on', 'status', 'off', 'status'):
            self.capture(action)
        self.capture('off', from_boot=True)
        self.assertEqual({argv[0] for argv in self.kernel.argv},
                         set(TOOLS) | {str(self.conntrack), str(self.core_binary)})
        # conntrack and sing-box are the test's stand-ins here; the controller's own paths:
        fresh = runpy.run_path(str(CONTROLLER), run_name='offline_controller_paths')
        self.assertEqual({name: fresh[name] for name in ('IP', 'NFT', 'SS', 'SYSTEMCTL', 'RUNUSER', 'PYTHON',
                                                          'CONNTRACK', 'CORE')},
                         {'IP': '/usr/sbin/ip', 'NFT': '/usr/sbin/nft', 'SS': '/usr/bin/ss',
                          'SYSTEMCTL': '/usr/bin/systemctl', 'RUNUSER': '/usr/sbin/runuser',
                          'PYTHON': '/usr/bin/python3', 'CONNTRACK': '/usr/sbin/conntrack',
                          'CORE': Path('/usr/bin/sing-box')})

    def test_commands_get_neither_the_callers_directory_nor_its_environment(self):
        calls = []
        def record(args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        self.g['subprocess'] = SimpleNamespace(run=record)
        self.original['run'](['/usr/bin/true'])
        self.assertEqual(calls, [(['/usr/bin/true'], {
            'input': None, 'text': True, 'capture_output': True, 'timeout': 35, 'cwd': '/',
            'env': {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8'}, 'close_fds': True})])
        # Really run: a socket.py where the caller stands, and on its PYTHONPATH, is not what
        # an interpreter the controller starts imports, and none of its environment arrives.
        planted = self.root/'caller'
        planted.mkdir()
        (planted/'socket.py').write_text('raise SystemExit(42)\n')
        self.g['subprocess'] = subprocess
        with contextlib.chdir(planted), mock.patch.dict(os.environ, {'PYTHONPATH': str(planted), 'LC_ALL': 'C'}):
            result = self.original['run'](['/usr/bin/python3', '-c', 'import os, socket\n'
                                           'print(os.getcwd()); print(socket.__file__); print(sorted(os.environ))'])
        self.assertEqual(result.stdout.splitlines()[0::2], ['/', "['LANG', 'PATH']"])
        self.assertNotIn(str(planted), result.stdout)

    def test_the_karing_probe_imports_nothing_from_where_it_was_started(self):
        self.g['preflight'](self.state)
        argv, = [argv for argv in self.kernel.argv if argv[0] == '/usr/sbin/runuser']
        self.assertEqual(argv[:7], ('/usr/sbin/runuser', '-u', 'xq-proxy', '--', '/usr/bin/python3', '-I', '-c'))
        # runuser keeps the directory it was started in; its interpreter, so started, here:
        planted = self.root/'somewhere'
        planted.mkdir()
        marker = self.root/'planted-module-ran'
        (planted/'socket.py').write_text(f'open({str(marker)!r}, "w").close()\nraise SystemExit(42)\n')
        env = {'PATH': '/usr/bin:/bin', 'PYTHONPATH': str(planted)}
        source = 'import socket; print(socket.__file__)'
        result = subprocess.run([*argv[4:7], source], cwd=planted, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn(str(planted), result.stdout)
        self.assertFalse(marker.exists())
        # The same without -I: the directory, and PYTHONPATH, come first, and the planted module runs.
        result = subprocess.run([argv[4], '-c', source], cwd=planted, env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 42)
        self.assertTrue(marker.exists())

    def test_an_ordinary_account_gets_one_message_and_nothing_is_looked_at(self):
        def looked_at(*args, **kwargs):
            raise AssertionError('the controller looked at root\'s state')
        self.g.update(os=Euid(1000), ENABLED=SimpleNamespace(exists=looked_at), load=looked_at,
                      STATEFILE=SimpleNamespace(exists=looked_at, read_text=looked_at))
        self.kernel.calls.clear()
        for action in ('on', 'off', 'status', 'boot-off', 'attach', 'nonsense'):
            with self.subTest(action):
                code, out, err = self.run_entry(None, argv=['xq-proxyctl', action])
                self.assertEqual((code, out, err), (1, '', 'xq-proxy: ' + NEED_ROOT + '\n'))
        self.assertEqual((self.syslog.records, self.kernel.calls), ([], []))
        self.assertFalse(os.path.lexists(self.lock_dir))

    def test_the_installed_form_runs_isolated_and_refuses_an_ordinary_account(self):
        if os.geteuid() == 0:
            self.skipTest('needs an account without root: as root this would run the real controller')
        line = CONTROLLER.read_text().split('\n', 1)[0]
        self.assertEqual(line, '#!/usr/bin/python3 -I')
        # What the kernel runs for the installed file: the interpreter, its one argument, the file.
        interpreter, _, argument = line[2:].partition(' ')
        sbin = self.root/'sbin'
        sbin.mkdir()
        installed = sbin/'xq-proxyctl'
        shutil.copyfile(CONTROLLER, installed)
        marker = self.root/'planted-module-ran'
        (sbin/'socket.py').write_text(f'open({str(marker)!r}, "w").close()\nraise SystemExit(42)\n')
        env = {'PATH': '/usr/bin:/bin', 'PYTHONPATH': str(sbin), 'HOME': str(self.root)}
        result = subprocess.run([interpreter, argument, str(installed), 'status'], cwd=sbin, env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, '', 'xq-proxy: ' + NEED_ROOT + '\n'))
        self.assertFalse(marker.exists())
        # Without -I the file's own directory comes first, and a module planted there would run as root.
        result = subprocess.run([interpreter, str(installed), 'status'], cwd=sbin, env=env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 42)
        self.assertTrue(marker.exists())

    # The control lock.

    def test_the_control_lock_is_roots_alone_and_its_wait_is_bounded(self):
        clock = Clock()
        self.g['time'] = clock
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.as_root('status'), 0, out.getvalue())
        lock = self.lock_dir/'lock'
        self.assertEqual([(stat.S_IFMT(info.st_mode), stat.S_IMODE(info.st_mode), info.st_uid)
                          for info in (os.lstat(self.lock_dir), os.lstat(lock))],
                         [(stat.S_IFDIR, 0o700, os.getuid()), (stat.S_IFREG, 0o600, os.getuid())])
        waited = (f'另一个 xq-proxyctl 正在执行：等待 60 秒后仍未拿到控制锁 {lock}；请等它结束后重试')
        # A wait without a bound would hang here: the alarm turns it into a failure.
        def unbounded(*_):
            raise AssertionError('the controller waited for the lock without a bound')
        signal.signal(signal.SIGALRM, unbounded)
        self.addCleanup(signal.signal, signal.SIGALRM, signal.SIG_DFL)
        self.addCleanup(signal.alarm, 0)
        signal.alarm(20)
        with open(lock, 'rb') as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            # No subTest here: the first wait without a bound ends the test, and with it the hold.
            for action in ('on', 'off', 'status', 'boot-off'):
                world, clock.slept = self.world(), []
                self.kernel.calls.clear()
                with self.assertRaises(RuntimeError, msg=action) as caught, contextlib.redirect_stdout(io.StringIO()):
                    self.as_root(action)
                self.assertEqual(str(caught.exception), waited, action)
                self.assertAlmostEqual(sum(clock.slept), 60, delta=0.2, msg=action)
                self.assertEqual((self.kernel.calls, self.world()), ([], world), action)
            with self.subTest('attach, which systemd runs while on() holds the lock'):
                clock.slept = []
                with contextlib.redirect_stdout(io.StringIO()):
                    self.as_root('attach')
                self.assertEqual(clock.slept, [])
            with self.subTest('released while it is waited for'):
                clock.slept = []
                clock.on_sleep = lambda count: count == 5 and fcntl.flock(other, fcntl.LOCK_UN)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(self.as_root('status'), 0)
                self.assertEqual(len(clock.slept), 5)

    def test_a_controller_that_waits_out_anothers_hold_gives_its_message_alone(self):
        # Another controller holds the lock, an ON or an OFF under way: what is on record is that one's
        # to change, and this one changed nothing. Neither "the last OFF did not complete" nor any other
        # hint read from the record now: the message, which says to retry once the other has ended.
        clock = Clock()
        self.g['time'] = clock
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.as_root('status'), 0)     # the lock, as any command before leaves it
        lock = self.lock_dir/'lock'
        message = LOCK_BUSY.format(lock)
        def unbounded(*_):
            raise AssertionError('the controller waited for the lock without a bound')
        signal.signal(signal.SIGALRM, unbounded)
        self.addCleanup(signal.signal, signal.SIGALRM, signal.SIG_DFL)
        self.addCleanup(signal.alarm, 0)
        signal.alarm(20)
        def off_under_way():
            # Its marker gone, its guard, core and rules still there: what INCOMPLETE_OFF names, once it stops.
            self.enabled.unlink()
            self.patch_state(phase='disabling')
            self.assertEqual(self.g['recovery_hint'](), INCOMPLETE_OFF)
        def on_under_way():
            self.enabled.write_text('on\n')
            self.patch_state(phase='starting')
            self.assertEqual(self.g['recovery_hint'](), OFF_HINT)
        with open(lock, 'rb') as other:
            fcntl.flock(other, fcntl.LOCK_EX)
            # No subTest here: the first wait without a bound ends the test, and with it the hold.
            for label, prepare in (('an OFF under way', off_under_way), ('an ON under way', on_under_way)):
                prepare()
                for action in ('on', 'off', 'status', 'boot-off'):
                    self.syslog.records.clear()
                    clock.slept = []
                    code, out, err = self.run_entry(None, argv=['xq-proxyctl', action])
                    self.assertEqual((code, out, err), (1, '', 'xq-proxy: ' + message + '\n'), (label, action))
                    self.assertEqual(self.syslog.records, [(syslog.LOG_ERR, 'controller failed: ' + message)])
                    self.assertAlmostEqual(sum(clock.slept), 60, delta=0.2, msg=(label, action))

    def test_a_control_lock_that_is_not_roots_alone_is_refused(self):
        not_alone = (f'控制锁目录 {self.lock_dir} 不是 root 专用的目录（应为 root 所有、权限 0700，且不是符号链接）；'
                     '拒绝执行。核实后删除它再重试（/run 每次启动都会重建）')
        lock = self.lock_dir/'lock'
        elsewhere = self.root/'elsewhere'
        def symlinked_dir():
            elsewhere.mkdir(mode=0o700)
            self.lock_dir.symlink_to(elsewhere)
        def other_owner():
            self.lock_dir.mkdir(mode=0o700)
            self.g['LOCK_OWNER'] = os.getuid() + 1
        def linked_lock():
            self.lock_dir.mkdir(mode=0o700)
            elsewhere.write_text('kept\n')
            lock.symlink_to(elsewhere)
        def fifo_lock():
            self.lock_dir.mkdir(mode=0o700)
            os.mkfifo(lock, 0o600)
        def shared_lock(mode=0o644):
            self.lock_dir.mkdir(mode=0o700)
            lock.write_text('')
            lock.chmod(mode)
        def shared_dir(mode):
            self.lock_dir.mkdir()
            self.lock_dir.chmod(mode)
        file_refused = f'控制锁 {lock} 不是 root 专用的普通文件（应为 root 所有、权限 0600）；拒绝执行'
        cases = (('a link to a directory', symlinked_dir, not_alone),
                 ('open to others', lambda: shared_dir(0o755), not_alone),
                 # Its group is not root alone either: neither to look into, nor to write.
                 ('open to its group', lambda: shared_dir(0o750), not_alone),
                 ('writable by its group', lambda: shared_dir(0o770), not_alone),
                 ('another owner', other_owner, not_alone),
                 ('a regular file in its place', lambda: self.lock_dir.write_text(''), not_alone),
                 ('the lock a link', linked_lock,
                  f'无法打开控制锁 {lock}（Too many levels of symbolic links）；拒绝执行'),
                 ('the lock a FIFO', fifo_lock, file_refused),
                 ('the lock readable by others', shared_lock, file_refused),
                 ('the lock readable by its group', lambda: shared_lock(0o640), file_refused),
                 ('the lock writable by its group', lambda: shared_lock(0o660), file_refused))
        for label, change, refused in cases:
            with self.subTest(label):
                self.reset()
                shutil.rmtree(elsewhere, ignore_errors=True)
                if os.path.lexists(elsewhere):
                    elsewhere.unlink()
                change()
                self.kernel.calls.clear()
                with self.assertRaises(RuntimeError) as caught:
                    self.as_root('status')
                self.assertEqual(str(caught.exception), refused)
                self.assertEqual(self.kernel.calls, [])
                if label == 'the lock a link':
                    self.assertEqual(elsewhere.read_text(), 'kept\n')
                if os.path.islink(self.lock_dir):
                    self.lock_dir.unlink()
                else:
                    shutil.rmtree(self.lock_dir, ignore_errors=True)
                    if os.path.lexists(self.lock_dir):
                        self.lock_dir.unlink()

    # The privileged DNS entry.

    def unit(self, ambient=CORE_CAPS, bounding=CORE_CAPS):
        self.kernel.unit_caps = {'AmbientCapabilities': ambient, 'CapabilityBoundingSet': bounding}

    def threshold(self, value):
        path = self.sysctl/'ipv4'/'ip_unprivileged_port_start'
        if value is None:
            path.unlink()
        else:
            path.write_text(value)

    def test_clean_on_refuses_an_entry_that_is_not_the_cores_alone(self):
        older = 'cap_net_admin cap_net_raw'         # the unit of every version before the entry moved
        try:
            int('many\n')
        except ValueError as exc:
            unreadable = (f'无法读取 net.ipv4.ip_unprivileged_port_start（{exc}），'
                          '无法确认 DNS 入口只属于代理核心')
        cases = (('threshold at the entry', lambda: self.threshold('40\n'), THRESHOLD_FAULT.format(40)),
                 ('every port unprivileged', lambda: self.threshold('0\n'), THRESHOLD_FAULT.format(0)),
                 ('threshold unreadable', lambda: self.threshold('many\n'), unreadable),
                 ('the unit of an older version', lambda: self.unit(older, older),
                  UNIT_FAULT.format('AmbientCapabilities、CapabilityBoundingSet')),
                 ('bounding set without it', lambda: self.unit(bounding=older), UNIT_FAULT.format('CapabilityBoundingSet')),
                 ('systemd cannot answer',
                  lambda: setattr(self.kernel, 'unit_show_error', (1, 'Failed to connect to bus: No such file or directory')),
                  '无法读取 xq-proxy.service 的能力设置：Failed to connect to bus: No such file or directory'),
                 ('both', lambda: (self.threshold('40\n'), self.unit(older, CORE_CAPS)),
                  THRESHOLD_FAULT.format(40) + '；' + UNIT_FAULT.format('AmbientCapabilities')))
        for label, change, cause in cases:
            with self.subTest(label):
                self.reset()
                self.make_off()
                change()
                self.assert_clean_on_refused(cause)
                self.assertEqual((self.kernel.handshakes, self.kernel.checked), ([], []))
        for label, value in (('one above the entry', '41\n'), ('a kernel without the sysctl', None)):
            with self.subTest(label):
                self.reset()
                self.make_off()
                self.threshold(value)
                result, output = self.capture('on')
                self.assertEqual(result, 0, output)

    def test_first_on_over_residue_refuses_an_entry_other_uids_could_bind(self):
        # Without an ON marker there is no entry of the core's to take back: refused like a clean ON's.
        self.make_off()
        self.kernel.guard, self.kernel.table = True, self.g['guard_text'](self.state, dns_active=False)
        self.threshold('40\n')
        self.assert_on_refused(THRESHOLD_FAULT.format(40))
        self.assertEqual(self.kernel.handshakes, [])

    def test_a_runtime_marker_left_behind_keeps_a_first_on_on_the_clean_path(self):
        self.make_off()
        self.runtime.write_text('on\n')
        self.kernel.karing_connect_error = ConnectionRefusedError(111, 'Connection refused')
        before = self.world()
        with self.assertRaises(RuntimeError) as caught:
            self.capture('on')
        # Refused as a clean OFF refuses: before the first change, and saying so.
        self.assertEqual(str(caught.exception), KARING_FAILED + REFUSED + UNCHANGED)
        self.assertEqual((self.mutations(), self.world()), ([], before))
        # Nor is it named an OFF that did not complete: the marker alone keeps no ON from this path.
        code, out, err = self.run_entry('on')
        self.assertEqual((code, out, err), (1, '', 'xq-proxy: ' + KARING_FAILED + REFUSED + UNCHANGED + '\n'))
        self.assertEqual(self.g['recovery_hint'](), None)
        # Beside a rule of this feature's it is: OFF is the way on.
        self.kernel.rules4.append({'priority': 18402, 'src': 'all', 'table': '20260'})
        self.assertEqual(self.g['recovery_hint'](), INCOMPLETE_OFF)
        self.kernel.rules4.pop()
        self.kernel.karing_connect_error = None
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)

    def test_status_names_what_keeps_the_entry_from_the_core_before_a_stopped_core(self):
        self.threshold('40\n')
        self.kernel.core = False
        self.kernel.tun_gone()
        result, output = self.capture('status')
        issues = [line[len('检查异常：'):] for line in output.splitlines() if line.startswith('检查异常：')]
        self.assertEqual(result, 1, output)
        self.assertEqual(issues[:2], [THRESHOLD_FAULT.format(40), '代理核心未运行'])
        # An ON that has not completed comes first, the unit's capability with the threshold.
        self.unit(bounding='cap_net_admin cap_net_raw')
        self.patch_state(phase='starting')
        result, output = self.capture('status')
        issues = [line[len('检查异常：'):] for line in output.splitlines() if line.startswith('检查异常：')]
        self.assertEqual(issues[:4], [NOT_COMPLETE, THRESHOLD_FAULT.format(40),
                                      UNIT_FAULT.format('CapabilityBoundingSet'), '代理核心未运行'])
        # OFF does not use the entry: neither is residue.
        self.capture('off')
        result, output = self.capture('status')
        self.assertEqual(result, 0, output)

    def test_repeated_on_keeps_the_entry_under_a_lowered_threshold_and_says_so(self):
        # Refusing would only keep a core started again from taking back its own entry.
        self.threshold('0\n')
        pid = self.kernel.main_pid
        result, output = self.capture('on')
        self.assertEqual(result, 1, output)
        self.assertIn('检查异常：' + THRESHOLD_FAULT.format(0), output)
        self.assertEqual(self.kernel.main_pid, pid)
        self.assertIn('dns_nat_output', chains(self.kernel.table))
        self.assertEqual(self.load_state()['phase'], 'active')

    def test_repeated_on_refuses_a_unit_that_cannot_bind_the_entry(self):
        older = 'cap_net_admin cap_net_raw'
        with self.subTest('the full guard on record: nothing is changed'):
            self.unit(older, older)
            self.assert_on_refused(UNIT_FAULT.format('AmbientCapabilities、CapabilityBoundingSet'))
        with self.subTest('the guard lost: the block-only guard first'):
            self.reset()
            self.lose_guard('table deleted')
            self.unit(ambient=older)
            with self.assertRaises(RuntimeError) as caught:
                self.capture('on')
            self.assertEqual(str(caught.exception), PENDING + UNIT_FAULT.format('AmbientCapabilities') + '。'
                             + BLOCKING + BLOCKING_WAYS)
            self.assertTrue(self.kernel.guard)
            self.assertNotIn('dns_nat_output', chains(self.kernel.table))
            self.assertNotIn(RESTART, self.kernel.calls)
            self.unit()
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)

    # The entry moved: from 1053, which every controller before used and none recorded, to 40.

    def older_controllers_on(self, mappings=2):
        """A healthy ON as the controllers before the move left it: their guard loaded and on
        record without a source digest, a core on 127.0.0.1:1053, mappings to it, no entry recorded."""
        old = self.kernel.table
        for word in ('sport 40 ', 'dport 40 ', '@th,240,16 40 '):
            old = old.replace(word, word.replace('40', '1053'))
        old = old.replace('127.0.0.1:40\n', '127.0.0.1:1053\n')
        self.assertEqual(old.count('1053'), 8)
        self.kernel.table = old
        config = json.loads(self.config.read_text())
        for inbound in config['inbounds']:
            if inbound.get('listen_port') == 40:
                inbound['listen_port'] = 1053
        self.config.write_text(json.dumps(config, indent=2) + '\n')
        self.state.update(guard_digest=sha256(old), running_config_digest=sha256(self.config.read_bytes()))
        for key in ('guard_source', 'dns_port'):
            del self.state[key]
        self.save(self.state)
        # ss is asked for port 40: the old core is not there.
        self.kernel.listening = {'-t': False, '-u': False}
        attach = self.kernel.on_restart
        def new_core():
            self.kernel.listening = {'-t': True, '-u': True}
            attach()
        self.kernel.on_restart = new_core
        self.kernel.zone_entries = [LEGACY_ENTRY.format(mark=DNS_MARK)] * mappings

    def assert_moved_before_the_full_guard(self, loads=0):
        """The first load is the block-only form, the mappings are gone before the next (the full one)."""
        self.assertNotIn('dns_nat_output', chains(self.kernel.loads[loads]))
        self.assertIn('dns_nat_output', chains(self.kernel.loads[loads + 1]))
        self.assertIn('th dport 53 ct mark set ct mark | 0x2000000 dnat ip to 127.0.0.1:40\n', self.kernel.loads[loads + 1])
        nft = [index for index, call in enumerate(self.kernel.calls) if call == ('nft','-f','-')]
        deletes = [index for index, call in enumerate(self.kernel.calls)
                   if call[1:] == CONNTRACK_DELETE and index > nft[loads]]
        self.assertTrue(deletes)
        self.assertTrue(all(index < nft[loads + 1] for index in deletes), (nft, deletes))
        self.assertEqual([entry for entry in self.kernel.zone_entries if 'sport=1053' in entry], [])

    def test_status_names_an_entry_still_to_be_moved(self):
        self.older_controllers_on()
        result, output = self.capture('status')
        self.assertEqual(result, 1, output)
        self.assertIn('检查异常：' + MOVE_PENDING, output)
        self.assertIn('检查异常：' + STALE_GUARD, output)
        # The loaded guard of the controllers before translates to their entry, and status says so.
        self.assertIn('DNS 接管：应用 IPv4 TCP/UDP 53 → 127.0.0.1:1053 → 代理 DoH；WSL 继续管理 resolver', output)

    def test_on_moves_the_mappings_off_the_old_entry_before_the_new_guard(self):
        self.older_controllers_on()
        pid = self.kernel.main_pid
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assert_moved_before_the_full_guard()
        state = self.load_state()
        self.assertEqual((state['dns_port'], state['phase'], state['dns_active']), (40, 'active', True))
        # The core is started again on the new entry, although it was running; the move alone says so.
        self.assertEqual(self.kernel.calls.count(RESTART), 1)
        endpoint = (state['host'], state['interface'], state['uid'])
        self.assertEqual(self.g['core_faults'](state, endpoint), [])
        self.assertEqual(self.g['core_faults'](state, endpoint, 1053), ['DNS 入口已从 127.0.0.1:1053 改为 127.0.0.1:40'])
        self.assertNotEqual(self.kernel.main_pid, pid)
        self.assertIn((syslog.LOG_INFO, MOVE_EVENT), self.syslog.records)
        self.assertNotIn(MOVE_PENDING, output)

    def test_an_older_controllers_off_residue_is_moved_once_the_checks_have_passed(self):
        self.older_controllers_on()
        # Its OFF stopped after the routes: no ON marker, its guard and mappings left.
        self.enabled.unlink()
        self.runtime.unlink()
        self.kernel.core = False
        self.kernel.tun_gone()
        self.kernel.forget_routes()
        self.patch_state(phase='disabling')
        with self.subTest('a check refuses: nothing is loaded'):
            self.kernel.main_routes.append({'dst': '172.30.255.0/30', 'dev': 'eth9'})
            with self.assertRaisesRegex(RuntimeError, 'TUN subnet overlaps an existing route'):
                self.capture('on')
            self.assertEqual(self.kernel.loads, [])
            self.assertEqual(len(self.kernel.zone_entries), 2)
            self.kernel.main_routes.pop()
        result, output = self.capture('on')
        self.assertEqual(result, 0, output)
        self.assert_moved_before_the_full_guard()
        self.assertEqual(self.load_state()['dns_port'], 40)

    def test_a_move_that_cannot_delete_stays_block_only_and_both_ways_finish_it(self):
        for way in ('on', 'off', 'boot-off'):
            with self.subTest(way):
                self.reset()
                self.older_controllers_on()
                self.kernel.delete_error = (1, 'conntrack v1.4.8 (conntrack-tools): Operation failed: Operation not permitted')
                with self.assertRaises(RuntimeError) as caught:
                    self.capture('on')
                message = str(caught.exception)
                self.assertTrue(message.startswith(PENDING + '清理本功能 DNS conntrack 失败：删除 3 次后仍有 2 条映射；guard 保留：'),
                                message)
                self.assertTrue(message.endswith('。' + BLOCKING + BLOCKING_WAYS), message)
                self.assertEqual(len(self.kernel.loads), 1)
                self.assertNotIn('dns_nat_output', chains(self.kernel.table))
                self.assertNotIn(RESTART, self.kernel.calls)
                state = self.load_state()
                self.assertEqual((state['dns_active'], state['phase'], 'dns_port' in state), (False, 'starting', False))
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertIn('检查异常：' + PENDING + BLOCKING + '。请执行 xq_proxyon 继续，或执行 xq_proxyoff 关闭', output)
                self.assertIn('检查异常：' + MOVE_PENDING, output)
                self.kernel.delete_error = None
                if way == 'on':
                    result, output = self.capture('on')
                    self.assertEqual(result, 0, output)
                    self.assert_moved_before_the_full_guard(loads=1)
                    self.assertEqual(self.load_state()['dns_port'], 40)
                else:
                    result, output = self.capture('off', from_boot=way == 'boot-off')
                    self.assertEqual(result, 0, output)
                    self.assertEqual(self.kernel.zone_entries, [])
                    self.assertFalse(self.kernel.guard)

    def test_off_and_boot_off_delete_mappings_to_either_entry(self):
        for from_boot in (False, True):
            for label, older in (('recorded by an older controller', True), ('recorded by this one', False)):
                with self.subTest(label, boot=from_boot):
                    self.reset()
                    if older:
                        self.older_controllers_on(mappings=1)
                    self.kernel.zone_entries = [LEGACY_ENTRY.format(mark=DNS_MARK), ZONE_ENTRY.format(mark=DNS_MARK)]
                    result, output = self.capture('off', from_boot=from_boot)
                    self.assertEqual(result, 0, output)
                    self.assertEqual(self.kernel.zone_entries, [])
                    self.assertFalse(self.kernel.guard)
                    self.assertEqual(self.load_state()['phase'], 'off')

    # status: what an ON that has not completed, and its runtime marker, look like; exit codes.

    def test_status_says_an_on_has_not_completed_until_attach_has_seen_its_core(self):
        with self.subTest('a first ON whose core does not come up'):
            self.make_off()
            def taken():
                self.kernel.listen(FOREIGN_LISTENER, FOREIGN_HOLDER)
                self.original['attach']()
            self.kernel.on_restart = taken
            with self.assertRaises(RuntimeError):
                self.capture('on')
            self.assertEqual(self.load_state()['phase'], 'starting')
            result, output = self.capture('status')
            self.assertEqual(result, 1, output)
            issues = [line for line in output.splitlines() if line.startswith('检查异常：')]
            self.assertEqual(issues[0], '检查异常：' + NOT_COMPLETE)
            self.kernel.foreign_listeners.clear()
            self.kernel.on_restart = self.original['attach']
            result, output = self.capture('on')
            self.assertEqual(result, 0, output)
            self.assertEqual(self.load_state()['phase'], 'active')
        for label, phase in (('an ON stopped after its restart', 'starting'),
                             ('recorded by an older controller that did not complete', 'off')):
            with self.subTest(label):
                self.reset()
                self.patch_state(phase=phase)
                result, output = self.capture('status')
                self.assertEqual(result, 1, output)
                self.assertEqual([line for line in output.splitlines() if line.startswith('检查异常：')],
                                 ['检查异常：' + NOT_COMPLETE])
        with self.subTest('no phase recorded at all'):
            self.reset()
            del self.state['phase']
            self.save(self.state)
            self.assertEqual(self.capture('status')[0], 1)

    def test_status_exit_codes_and_the_runtime_marker(self):
        self.assertEqual(self.capture('status')[0], 0)
        self.runtime.unlink()
        result, output = self.capture('status')
        self.assertEqual(result, 1, output)
        self.assertIn(f'检查异常：运行期标记 {self.runtime} 缺失（新开的 Bash 不会清除旧的代理环境变量）', output)
        self.assertEqual(self.capture('on')[0], 0)
        self.assertEqual(self.runtime.read_text(), 'on\n')
        self.assertEqual(stat.S_IMODE(self.runtime.stat().st_mode), 0o644)     # proxy.bash reads it as the user
        self.assertEqual(self.capture('off')[0], 0)
        self.assertFalse(os.path.lexists(self.runtime))
        self.runtime.write_text('on\n')
        result, output = self.capture('status')
        self.assertEqual(result, 1, output)
        self.assertIn('代理状态：OFF，但存在残留配置', output)
        self.assertIn(f'检查异常：OFF 状态仍有运行期标记 {self.runtime}（新开的 Bash 仍按 ON 清除代理环境变量）', output)
        self.assertEqual(self.capture('off')[0], 0)
        self.assertEqual(self.capture('status')[0], 0)

    # First-time installer: it executes this controller's source to render its kernel probes.

    def installer(self):
        """install.py's namespace, live (its functions' globals), as an offline test can patch it."""
        loaded = runpy.run_path(str(Path(__file__).with_name('install.py')), run_name='offline_installer_test')
        return loaded['command'].__globals__

    def test_installer_runs_isolated_and_gives_commands_nothing_of_the_caller(self):
        self.assertEqual(Path(__file__).with_name('install.py').read_text().split('\n', 1)[0], '#!/usr/bin/python3 -I')
        installer = self.installer()
        calls = []
        def record(args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        installer['subprocess'] = SimpleNamespace(run=record, TimeoutExpired=subprocess.TimeoutExpired)
        installer['command']('true')
        (args, kwargs), = calls
        self.assertEqual(args[1:], [])
        self.assertTrue(os.path.isabs(args[0]))
        self.assertEqual(kwargs, {'input': None, 'text': True, 'capture_output': True, 'timeout': 30, 'cwd': '/',
                                  'env': {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'},
                                  'close_fds': True})

    def test_installer_requires_the_core_unit_to_bind_the_privileged_entry(self):
        installer = self.installer()
        issue = installer['unit_capability_issue']
        shipped = Path(__file__).with_name('xq-proxy.service').read_text()
        self.assertIsNone(issue(shipped))
        bounding = 'CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_RAW CAP_NET_BIND_SERVICE\n'
        self.assertIn(bounding, shipped)
        for label, text, said in (
                ('the unit of every version before', shipped.replace(' CAP_NET_BIND_SERVICE', ''),
                 'xq-proxy.service AmbientCapabilities= lacks CAP_NET_BIND_SERVICE'),
                ('bounding set without it', shipped.replace(bounding, 'CapabilityBoundingSet=CAP_NET_ADMIN CAP_NET_RAW\n'),
                 'xq-proxy.service CapabilityBoundingSet= lacks CAP_NET_BIND_SERVICE'),
                ('an inverted set', shipped.replace(bounding, 'CapabilityBoundingSet=~CAP_SYS_ADMIN\n'),
                 'xq-proxy.service must set CapabilityBoundingSet= exactly once, as a plain list'),
                ('set twice', shipped.replace(bounding, bounding + 'CapabilityBoundingSet=\n'),
                 'xq-proxy.service must set CapabilityBoundingSet= exactly once, as a plain list')):
            with self.subTest(label):
                self.assertEqual(issue(text), said)
        # read_sources() refuses such a unit before anything is installed.
        source = self.root/'source'
        source.mkdir()
        shutil.copyfile(CONTROLLER, source/'xq-proxyctl')
        for name in ('xq-proxy.service', 'xq-proxy-boot.service', 'proxy.bash'):
            shutil.copyfile(Path(__file__).with_name(name), source/name)
        (source/'xq-proxy.service').write_text(shipped.replace(' CAP_NET_BIND_SERVICE', ''))
        checked = []
        def command(name, *args, check=True, data=None):
            checked.append((name, *args))
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        installer.update(SOURCE=source, command=command)
        with self.assertRaisesRegex(RuntimeError, re.escape('The archived core unit cannot bind the DNS entry: '
                                                            'xq-proxy.service AmbientCapabilities= lacks CAP_NET_BIND_SERVICE.')):
            installer['read_sources']()
        self.assertEqual(checked, [('bash', '-n')])
        shutil.copyfile(Path(__file__).with_name('xq-proxy.service'), source/'xq-proxy.service')
        self.assertEqual(sorted(installer['read_sources']()), sorted(['xq-proxyctl', 'xq-proxy.service',
                                                                     'xq-proxy-boot.service', 'proxy.bash']))
        # After daemon-reload: the unit as systemd shows it, in its lower case.
        shown = {}
        def systemctl(name, *args, check=True, data=None):
            self.assertEqual((name, *args), ('systemctl', 'show', '--property=AmbientCapabilities',
                                             '--property=CapabilityBoundingSet', 'xq-proxy.service'))
            return SimpleNamespace(**{'stdout': '', 'stderr': '', 'returncode': 0, **shown})
        installer['command'] = systemctl
        for out, said in ((f'AmbientCapabilities={CORE_CAPS}\nCapabilityBoundingSet={CORE_CAPS}\n', None),
                          ('CapabilityBoundingSet=cap_net_admin cap_net_raw\nAmbientCapabilities=cap_net_admin cap_net_raw\n',
                           'the loaded xq-proxy.service AmbientCapabilities lacks CAP_NET_BIND_SERVICE'),
                          (f'AmbientCapabilities={CORE_CAPS}\nCapabilityBoundingSet=cap_net_bind_service\n',
                           'the loaded xq-proxy.service CapabilityBoundingSet lacks CAP_NET_ADMIN CAP_NET_RAW')):
            with self.subTest(out):
                shown.update(stdout=out)
                self.assertEqual(installer['loaded_unit_issue'](), said)

    def test_installer_takes_the_entry_tools_and_routing_from_this_controller(self):
        installer = self.installer()
        scope = installer['controller_scope'](CONTROLLER.read_bytes())
        self.assertEqual(scope['DNS_PORT'], 40)
        self.assertEqual([scope[name] for name in installer['CONTROLLER_TOOLS']],
                         ['/usr/sbin/ip', '/usr/sbin/nft', '/usr/bin/ss', '/usr/bin/systemctl', '/usr/sbin/runuser',
                          '/usr/bin/python3', '/usr/sbin/conntrack'])
        # Each one by its absolute path, and executable: none found through PATH.
        tools = self.root/'tools'
        tools.mkdir()
        fake = {}
        for name in installer['CONTROLLER_TOOLS']:
            fake[name] = str(tools/name.lower())
            Path(fake[name]).write_text('#!/bin/sh\n')
            Path(fake[name]).chmod(0o755)
        Path(fake['NFT']).chmod(0o644)
        Path(fake['CONNTRACK']).unlink()
        fake['SS'] = 'ss'
        self.assertEqual(installer['missing_tools'](fake),
                         [fake['NFT'], 'ss', fake['CONNTRACK'] + ' (package conntrack)'])
        # The routing ON adds, from the controller's own words, in a network namespace of its own.
        argv = installer['routing_probe'](scope)
        self.assertEqual(argv[:5], ['unshare', '--net', '--', '/bin/sh', '-c'])
        self.assertEqual(argv[5].splitlines(), [
            'set -e', '/usr/sbin/ip -4 route add blackhole default metric 32760 table 20260',
            '/usr/sbin/ip -6 route add unreachable default metric 1024 table 20260',
            '/usr/sbin/ip -4 rule add pref 18400 iif xq-tun lookup main',
            '/usr/sbin/ip -4 rule add pref 18401 uidrange 0-0 lookup main',
            '/usr/sbin/ip -4 rule add pref 18402 lookup 20260', '/usr/sbin/ip -6 rule add pref 18402 lookup 20260'])
        self.assertEqual([line for line in installer['routing_probe'](scope, ipv6=False)[5].splitlines() if ' -6 ' in line], [])
        # This kernel takes it, in a user and network namespace of the test's own: nothing of the host's changes.
        try:
            result = subprocess.run(['/usr/bin/unshare', '--user', '--map-root-user', *argv[1:]], capture_output=True,
                                    text=True, timeout=30, cwd='/', env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin'})
        except FileNotFoundError:
            self.skipTest('no unshare')
        if result.stderr.startswith('unshare:'):
            self.skipTest('no user namespace for the routing probe: ' + result.stderr.strip())
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        broken = argv[5].replace('uidrange 0-0', 'uidrange 0-x')
        result = subprocess.run(['/usr/bin/unshare', '--user', '--map-root-user', *argv[1:5], broken], capture_output=True,
                                text=True, timeout=30, cwd='/', env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin'})
        self.assertNotEqual(result.returncode, 0)

    def test_installer_checks_the_entry_port_threshold_and_the_resolver_as_the_controller(self):
        installer = self.installer()
        scope = installer['controller_scope'](CONTROLLER.read_bytes())
        sysctl = self.root/'proc-sys-net'
        (sysctl/'ipv4').mkdir(parents=True)
        path = sysctl/'ipv4'/'ip_unprivileged_port_start'
        lowered = ('net.ipv4.ip_unprivileged_port_start is {}: any user could bind the DNS entry 127.0.0.1:40. '
                   'Restore a value above 40 (the kernel default is 1024) first.')
        try:
            int('x\n')
        except ValueError as exc:
            unreadable = f'Cannot read net.ipv4.ip_unprivileged_port_start ({exc}).'
        for value, said in (('1024\n', None), ('41\n', None), ('40\n', lowered.format(40)), ('0\n', lowered.format(0)),
                            ('x\n', unreadable)):
            with self.subTest(threshold=value):
                path.write_text(value)
                self.assertEqual(installer['threshold_issue'](40, sysctl), said)
        path.unlink()
        self.assertIsNone(installer['threshold_issue'](40, sysctl))
        no_nameserver = 'The current resolver has no nameserver glibc accepts; establish normal OFF DNS first.'
        stale = 'Stale XQ TUN DNS found. Restore the original resolver with the previous setup before installing.'
        no_ipv4 = ('glibc asks no IPv4 nameserver among the first 3 of the current resolver; ON intercepts IPv4 '
                   'DNS only and blocks IPv6. Establish normal IPv4 OFF DNS first.')
        for data, said in ((b'nameserver 10.255.255.254\n', None),
                           (b'nameserver ::ffff:9.9.9.9\n', None),
                           (b'nameserver fd00::53\nnameserver 9.9.9.9\n', None),
                           (b' nameserver 10.255.255.254\n', no_nameserver),
                           (b'nameserver 10.255.255.254\r\n', no_nameserver),
                           (b'nameserver fd00::1\nnameserver fd00::2\nnameserver fd00::3\nnameserver 9.9.9.9\n', no_ipv4),
                           (b'nameserver 0.0.0.0\n', 'The current resolver contains an unusable nameserver address.'),
                           (b'nameserver 172.30.255.2\n', stale), (b'nameserver ::ffff:172.30.255.2\n', stale),
                           (self.managed, stale), (b'# Managed by xq-proxy\nnameserver 9.9.9.9\n', stale)):
            with self.subTest(resolver=data):
                self.assertEqual(installer['resolver_issue'](scope, data), said)

    def test_installer_counts_every_trace_of_a_deployment_as_a_conflict(self):
        installer = self.installer()
        scope = installer['controller_scope'](CONTROLLER.read_bytes())
        paths = installer['deployment_paths'](Path('/home/someone'), scope)
        for path in ('/usr/local/sbin/xq-proxyctl', '/home/someone/.config/xq/proxy.bash', '/run/xq-proxy-enabled',
                     '/run/xq-proxyctl', '/run/lock/xq-proxy.lock', '/etc/systemd/system/xq-proxy.service',
                     '/etc/systemd/system/xq-proxy.service.d', '/etc/systemd/system/xq-proxy-boot.service',
                     '/etc/systemd/system/multi-user.target.wants/xq-proxy-boot.service'):
            with self.subTest(path):
                self.assertIn(Path(path), paths)

    def test_installer_renders_both_guards_from_this_controller(self):
        installer = runpy.run_path(str(Path(__file__).with_name('install.py')), run_name='offline_installer_test')
        probes = installer['guard_probes'](CONTROLLER.read_bytes(), '172.21.32.1', 'eth0', 'xq_install_probe_1')
        expected = [self.g['guard_text']({'uid': 0, 'host': '172.21.32.1', 'interface': 'eth0'}, dns_active=active)
                    for active in (True, False)]
        self.assertEqual(probes, [text.replace('table inet xq_proxy {', 'table inet xq_install_probe_1 {', 1)
                                  for text in expected])
        self.assertTrue(all(probe.startswith('table inet xq_install_probe_1 {\n') for probe in probes))


if __name__ == '__main__':
    unittest.main(verbosity=2)
